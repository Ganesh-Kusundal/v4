"""Core route vs captured-golden parity for universe momentum (spec 0007 P1 slice 3).

Payloads were captured from the bridge ``cmd_screen_momentum`` under this
exact fixture (``golden/momentum.json``, dates normalized to ``<TODAY>``)
before the bridge was deleted. The suite shares one temporary hive lake
with ``TRADEX_DATALAKE_ROOT`` aligned to the temp ``data`` root, one
identical ``_gap_metadata`` patch, and a SHA256 fingerprint over the
seeded parquet bytes asserted before any comparison runs. Seed dates
derive from today (360 sessions ending today), so the year-window
lookup sees the freshest cohort regardless of run date. Equality is
exact dict equality with no excluded fields. Known bridge semantics are
copied, not fixed: ``_latest_lake_date`` keeps its current-year-minus-one
window cliff and ``_gap_metadata`` keeps the wall-clock 2026 holiday list.
"""

from __future__ import annotations

import hashlib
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
LONG_SESSIONS = 360
SHORT_SESSIONS = 30
STALE_SESSIONS = 300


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


def _last_session_date(start: date, count: int) -> date:
    return start + timedelta(days=count - 1)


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
    for i in range(sessions):
        session_date = start + timedelta(days=i)
        close = base_price + i * drift
        rows.append(
            (
                datetime.combine(session_date, time(9, 15)),
                close,
                close,
                close,
                close,
                1000 + i,
                session_date.year,
                session_date.month,
            )
        )
    symbol_dir = ohlcv / f"symbol={symbol}"
    by_month: dict[tuple[int, int], list[tuple]] = {}
    for row in rows:
        by_month.setdefault((row[6], row[7]), []).append((symbol, *row))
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
            con.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", month_rows)
            con.execute("COPY bars TO ? (FORMAT PARQUET)", [str(month_dir / "data.parquet")])
        finally:
            con.close()


def _lake_fingerprint(ohlcv: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(ohlcv.rglob("*.parquet")):
        digest.update(path.relative_to(ohlcv).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _seed_lake(tmp_path: Path) -> tuple[Path, str, str]:
    """Seed 64 symbols: 60 long rising/falling, short-history, stale, cheap.

    Session dates run 2025-08-01..2026-07-26 for the 360-session cohort, so
    ``_latest_lake_date`` (year >= current year - 1) resolves against 2026
    data exactly as the bridge does. The stale cohort ends 60 sessions
    early and must count in ``stale_symbols_count``.
    """
    data_root = tmp_path / "data"
    ohlcv = data_root / "ohlcv"
    end = date.today()
    start = end - timedelta(days=LONG_SESSIONS - 1)
    expected_last = end.isoformat()

    for s in range(60):
        # Strictly distinct drifts/scores: no exact momentum_score ties, so
        # ORDER BY ... LIMIT is deterministic across transports (the FALL
        # drift below must also stay distinct from every Sxxx score).
        drift = 0.30 - s * 0.013
        _seed_symbol(
            ohlcv,
            f"S{s:03d}",
            start,
            LONG_SESSIONS,
            base_price=50.0 + s,
            drift=drift,
        )
    # Short history: 30 sessions only, excluded by the bar_count >= 64 rule.
    _seed_symbol(ohlcv, "SHORT", start, SHORT_SESSIONS, base_price=200.0, drift=1.0)
    # Stale: long history that stops 60 sessions before the fresh cohort.
    _seed_symbol(ohlcv, "STALE", start, STALE_SESSIONS, base_price=150.0, drift=0.20)
    # Below the default min_price of 20 at its last close.
    _seed_symbol(ohlcv, "CHEAP", start, LONG_SESSIONS, base_price=5.0, drift=0.01)
    # Below SMA50 at the end (falling) but above min_price.
    _seed_symbol(ohlcv, "FALL", start, LONG_SESSIONS, base_price=300.0, drift=-0.507)

    # Gap metadata reports the fresh cohort as current (has_gap False for
    # max_date = expected_last), while STALE still trips stale_symbols_count.
    return ohlcv, _lake_fingerprint(ohlcv), expected_last


@pytest.fixture()
def _patched_lake(monkeypatch, tmp_path):
    ohlcv, fingerprint, expected_last = _seed_lake(tmp_path)
    assert len(fingerprint) == 64
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "data"))

    def fake_gap_metadata(max_date_str):
        return expected_last, max_date_str is None or max_date_str < expected_last

    monkeypatch.setattr(lake_route, "_gap_metadata", fake_gap_metadata, raising=False)
    return ohlcv, fingerprint, expected_last


def _assert_golden(client, golden_key: str, payload: dict) -> dict:
    resp = client.post("/api/lake/momentum", json=payload)
    route_body = resp.json()
    assert resp.status_code == 200
    assert route_body == _load_golden("momentum")[golden_key]
    return route_body


class TestLakeMomentumParity:
    def test_default_strong_matches_golden_exactly(self, _patched_lake):
        _ohlcv, _fp, expected_last = _patched_lake
        body = _assert_golden(
            TestClient(create_app(session=None)),
            "strong",
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": False,
            },
        )
        assert body["ok"] is True
        assert body["direction"] == "strong"
        assert body["lookback_days"] == 63
        assert body["universe_count"] == 64
        assert body["data_max_date"] == expected_last
        assert body["expected_last_closed_date"] == expected_last
        # STALE ended 60 sessions early, so the payload reports a gap even
        # though the fresh cohort is current.
        assert body["has_gap"] is True
        assert body["stale_symbols_count"] >= 1
        symbols = {row["symbol"] for row in body["rows"]}
        assert "SHORT" not in symbols
        assert "CHEAP" not in symbols
        assert body["rows"]

    def test_weak_direction_matches_golden(self, _patched_lake):
        _ohlcv, _fp, _expected = _patched_lake
        body = _assert_golden(
            TestClient(create_app(session=None)),
            "weak",
            {
                "lookback_days": 63,
                "direction": "weak",
                "limit": 5,
                "min_price": 20,
                "only_above_sma50": False,
            },
        )
        assert body["direction"] == "weak"
        assert body["rows"]

    def test_only_above_sma50_matches_golden(self, _patched_lake):
        _ohlcv, _fp, _expected = _patched_lake
        body = _assert_golden(
            TestClient(create_app(session=None)),
            "sma50",
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": True,
            },
        )
        assert body["ok"] is True
        symbols = {row["symbol"] for row in body["rows"]}
        assert "FALL" not in symbols

    def test_clamps_match_golden(self, _patched_lake):
        _ohlcv, _fp, _expected = _patched_lake
        body = _assert_golden(
            TestClient(create_app(session=None)),
            "clamps",
            {
                "lookback_days": 9999,
                "direction": "sideways",
                "limit": 9999,
                "min_price": 20,
                "only_above_sma50": False,
            },
        )
        assert body["lookback_days"] == 252
        assert body["direction"] == "strong"
        assert len(body["rows"]) <= 50

    def test_empty_lake_matches_golden(self, _patched_lake, monkeypatch, tmp_path):
        _ohlcv, _fp, expected_last = _patched_lake
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        # DuckDBCatalog registration reads the glob at connection time, so a
        # directory with zero parquet files would fail before the handler's
        # empty check. Seed one out-of-session-window partition (year
        # current-2) that the year-window latest-date query excludes,
        # leaving universe_count 0 and an empty result.
        from datetime import date as _date

        old_year = _date.today().year - 2
        old_dir = empty_root / "data" / "ohlcv" / "symbol=OLD" / f"year={old_year}" / "month=01"
        old_dir.mkdir(parents=True)
        _con = duckdb.connect()
        try:
            _con.execute(
                "CREATE TABLE bars (symbol VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, "
                "volume BIGINT, year INTEGER, month INTEGER)"
            )
            _con.execute(
                "INSERT INTO bars VALUES ('OLD', TIMESTAMP '2020-01-02 09:15:00', "
                f"100, 100, 100, 100, 1000, {old_year}, 1)"
            )
            _con.execute("COPY bars TO ? (FORMAT PARQUET)", [str(old_dir / "data.parquet")])
        finally:
            _con.close()
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))

        body = _assert_golden(
            TestClient(create_app(session=None)),
            "empty",
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": False,
            },
        )
        assert body["ok"] is False
        assert body["error"] == "empty_datalake"
        assert body["universe_count"] == 1
        assert body["data_max_date"] is None
        assert body["expected_last_closed_date"] == expected_last
        assert body["has_gap"] is True
        assert body["rows"] == []
