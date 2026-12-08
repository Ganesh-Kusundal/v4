"""Core correlation compute vs TS-captured golden parity (spec 0007 P2 Task 4).

Series fixtures: simulate/portfolio/correlation goldens. Expected matrices
captured from the TS ``computeCorr`` (``golden/correlation.json``). The
route test seeds the three series into a temp lake and asserts the full
analysis payload shape the BFF returns.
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
from tradex_interfaces.routes.lake_simulator import compute_correlation  # noqa: E402

HERE = Path(__file__).resolve().parent


def _load(name: str) -> dict:
    return json.loads((HERE / "golden" / f"{name}.json").read_text())


def _series() -> dict[str, list[dict]]:
    out = {}
    for name in ("simulate_fixture", "portfolio_fixture", "correlation_fixture"):
        fx = _load(name)
        out[fx["symbol"]] = [dict(b, volume=1000) for b in fx["bars"]]
    return out


class TestLakeCorrelationParity:
    def test_matrices_match_ts_golden(self):
        golden = _load("correlation")
        series = _series()
        codes = list(series.keys())

        pearson = compute_correlation(series, codes, 180, "pearson", include_regime=False)
        spearman = compute_correlation(series, codes, 180, "spearman", include_regime=False)

        assert pearson["correlation"]["matrix"] == golden["pearson"]
        assert spearman["correlation"]["matrix"] == golden["spearman"]
        assert pearson["correlation"]["labels"] == golden["labels"]
        assert pearson["coverage"]["observations"] == golden["common_dates"] - 1

    def test_regime_block_shape(self):
        series = _series()
        result = compute_correlation(
            series, list(series.keys()), 180, "pearson", include_regime=True
        )
        regime = result["regime"]
        assert regime is not None
        assert regime["params"]["edge_threshold"] == 0.55
        assert len(regime["density"]) == len(regime["dates"])
        assert len(regime["fused"]) == len(regime["dates"])
        assert len(regime["smoothed"]) == len(regime["dates"])

    def test_route_returns_analysis(self, monkeypatch, tmp_path):
        ohlcv = tmp_path / "data" / "ohlcv"
        for sym, bars in _series().items():
            lake_sym = sym.split(".")[0]
            rows = []
            for bar in bars:
                day = datetime.strptime(bar["time"], "%Y-%m-%d").date()
                rows.append(
                    (
                        lake_sym,
                        datetime.combine(day, time(9, 15)),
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
                month_dir = ohlcv / f"symbol={lake_sym}" / f"year={year}" / f"month={month:02d}"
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
                        "COPY bars TO ? (FORMAT PARQUET)", [str(month_dir / "data.parquet")]
                    )
                finally:
                    con.close()
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "data"))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/correlation",
            json={
                "codes": ["FIXTURE.NS", "FIXTURE2.NS", "FIXTURE3.NS"],
                "days": 180,
                "method": "spearman",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        golden = _load("correlation")
        assert body["correlation"]["matrix"] == golden["spearman"]
        assert body["via"] == "core"
        assert body["coverage"]["missing"] == []
