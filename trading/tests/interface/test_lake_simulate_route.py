"""Core simulate route contract (spec 0007 P2 Task 2; driver-backed since W4A T6).

Seeds the shared simulator fixture into a temp hive lake, then asserts the
route serves W3A driver results (BacktestEngine via the chart factories):
envelope, driver metrics shape, equity alignment with the window, plus
the validation and short-window error surfaces the BFF maps to 400s. The
TS-golden equality this file used to pin died with the deleted simulator
economics (W4A T6); driver semantics are pinned in replay/application tests.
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
    def test_default_case_serves_driver_results(self, _lake):
        fixture = json.loads((HERE / "golden" / "simulate_fixture.json").read_text())

        # sma_cross declares no stop, so the driver sizes to the 100k fallback
        # notional; capital must cover it or the run is a trader-visible 422
        # (same surface as the chart backtest route).
        resp = _client().post(
            "/api/lake/simulate",
            json={
                "symbol": "FIXTURE.NS",
                "strategy": "sma_crossover",
                "initial_capital": 1_000_000,
            },
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["source"] == "datalake"
        assert body["via"] == "core"
        # Driver (BacktestEngine) payload shape, shared with the chart route.
        assert set(body["metrics"]) == {
            "total_return",
            "sharpe",
            "max_drawdown",
            "num_trades",
            "num_rejected",
            "num_unfilled",
            "total_fees",
        }
        assert isinstance(body["trades"], list)
        assert body["params"]["strategy"] == "sma_crossover"
        assert body["params"]["fast_period"] == 15
        assert body["params"]["slow_period"] == 45
        # Default window is the last 252 fixture bars; one equity point per day.
        assert body["trading_days"] == min(252, len(fixture["bars"]))
        assert len(body["equity_curve"]) == body["trading_days"]
        assert body["start_date"] == fixture["bars"][-body["trading_days"]]["time"]
        assert body["end_date"] == fixture["bars"][-1]["time"]

    def test_default_capital_trades_without_cash_rejections(self, _lake):
        """The engine sizes a buy to the cash it has, so the default request
        runs instead of failing on an order the capital cannot pay for."""
        resp = _client().post(
            "/api/lake/simulate",
            json={"symbol": "FIXTURE.NS", "strategy": "sma_crossover"},
        )
        assert resp.status_code == 200, resp.text
        buys = [t for t in resp.json()["trades"] if t["side"] == "BUY"]
        assert buys and not any(t["rejected"] for t in buys)

    def test_applied_block_declares_driver_usage(self, _lake):
        """params echo the request; ``applied`` states what the driver used.

        stop/target/commission/slippage/position_size must be flagged NOT
        applied (the engine's own fee schedule and the factory's sizing are
        what ran), while fast/slow and capital are applied via sma_cross.
        """
        resp = _client().post(
            "/api/lake/simulate",
            json={
                "symbol": "FIXTURE.NS",
                "strategy": "sma_crossover",
                "initial_capital": 1_000_000,
                "fast_period": 5,
                "slow_period": 20,
                "stop_loss_pct": 3,
                "take_profit_pct": 9,
                "commission_bps": 50,
                "slippage_bps": 25,
                "position_size_pct": 50,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # Request echo stays (sanitised), but is not mistaken for applied.
        assert body["params"]["stop_loss_pct"] == 3.0
        assert body["params"]["commission_bps"] == 50.0
        applied = body["applied"]
        assert applied["driver"] == "sma_cross"
        assert applied["driver_params"] == {"fast": 5, "slow": 20}
        assert applied["initial_capital"] is True
        assert applied["stop_loss_pct"] is False
        assert applied["take_profit_pct"] is False
        assert applied["commission_bps"] is False
        assert applied["slippage_bps"] is False
        assert applied["position_size_pct"] is False
        assert applied["fees"] == "engine_fee_schedule"

    def test_unavailable_strategies_are_rejected(self, _lake):
        """breakout_channel/bollinger_reversion have no driver factory."""
        from tradex_interfaces.routes.lake_simulator import (
            VALID_STRATEGIES,
            SimulateValidationError,
            sanitize_simulate_params,
        )

        assert VALID_STRATEGIES == {"sma_crossover", "rsi_mean_reversion"}
        for name in ("breakout_channel", "bollinger_reversion"):
            with pytest.raises(SimulateValidationError):
                sanitize_simulate_params({"symbol": "FIXTURE.NS", "strategy": name})
            resp = _client().post(
                "/api/lake/simulate",
                json={"symbol": "FIXTURE.NS", "strategy": name},
            )
            assert resp.status_code == 400, (name, resp.text)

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

    def test_date_range_window_matches_fixture_window(self, _lake):
        fixture = json.loads((HERE / "golden" / "simulate_fixture.json").read_text())
        in_window = [
            b for b in fixture["bars"] if "2026-03-02" <= b["time"] <= "2026-04-30"
        ]

        resp = _client().post(
            "/api/lake/simulate",
            json={
                "symbol": "FIXTURE.NS",
                "strategy": "sma_crossover",
                "start_date": "2026-03-02",
                "end_date": "2026-04-30",
                "initial_capital": 1_000_000,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["trading_days"] == len(in_window)
        assert len(body["equity_curve"]) == len(in_window)
        assert body["start_date"] == "2026-03-02"
        assert body["end_date"] == "2026-04-30"
