"""Backtesting Lab: the research run reports standard numbers and honours square-off.

A scratch lake (``TRADEX_DATALAKE_ROOT``) holds two 1-minute sessions of a sine
price for ``ZZWAVE`` (both strategies trade it) and a flat one for ``ZZFLAT``.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tradex_domain.timezones import IST_ZONE  # noqa: E402
from tradex_interfaces.routes.research import create_research_router  # noqa: E402

_DAYS = (date(2026, 9, 23), date(2026, 9, 24))
_CLOSE_AT = (15, 0)
_METRIC_KEYS = {
    "num_round_trips", "win_rate", "profit_factor", "expectancy", "avg_win", "avg_loss",
    "largest_win", "largest_loss", "avg_holding_minutes", "max_consecutive_losses",
    "net_profit", "benchmark_return", "cagr", "volatility", "sortino", "calmar",
    "exposure", "open_at_day_end",
}
_OLD_METRIC_KEYS = {
    "total_return", "sharpe", "max_drawdown", "num_trades", "num_rejected",
    "num_unfilled", "total_fees",
}


def _frame(symbol: str, price: Any) -> pd.DataFrame:
    rows = []
    for day_no, day in enumerate(_DAYS):
        for minute in range(375):
            px = round(price(day_no * 375 + minute), 2)
            rows.append(
                {
                    "symbol": symbol, "exchange": "NSE", "kind": "equity", "timeframe": "1m",
                    "timestamp": datetime.combine(day, datetime.min.time())
                    + timedelta(hours=9, minutes=15 + minute),
                    "open": px, "high": px + 0.5, "low": px - 0.5, "close": px,
                    "volume": 1000,
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture(autouse=True)
def lake(tmp_path, monkeypatch):
    from tradex_market_data.lake_writer import LakeWriter
    from tradex_market_data.parquet_storage import ParquetStorage

    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    writer = LakeWriter(root=str(tmp_path), store=ParquetStorage(str(tmp_path)))
    writer.upsert(_frame("ZZWAVE", lambda i: 1000 + 20 * math.sin(i / 25.0)))
    writer.upsert(_frame("ZZFLAT", lambda i: 500.0))


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_research_router())
    return TestClient(app)


def _epoch(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time(), tzinfo=IST_ZONE).timestamp())


def _run(client: TestClient, symbol="ZZWAVE", strategy="sma_cross", params=None) -> dict[str, Any]:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": [f"NSE:{symbol}"],
            "strategy": {"id": strategy, "params": params or {}},
            "initial_capital": 100000,
            "interval": "5m",
            "from": _epoch(_DAYS[0]),
            "to": _epoch(_DAYS[1] + timedelta(days=1)),
        },
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        body = client.get(f"/api/research/runs/{run_id}").json()
        if body["status"] != "running":
            assert body["status"] == "completed", body["error"]
            return body["result"]
        time.sleep(0.05)
    raise AssertionError("run did not settle")


def _ist(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=UTC).astimezone(IST_ZONE)


def test_run_reports_the_standard_metrics(client):
    result = _run(client)
    assert _METRIC_KEYS <= result["metrics"].keys()
    assert result["metrics"]["num_round_trips"] > 0
    equity, bench = result["equity_curve"], result["benchmark_curve"]
    assert len(equity) == len(bench) > 0
    assert [p["time"] for p in equity] == [p["time"] for p in bench]
    assert bench[0]["value"] == pytest.approx(100000)
    assert result["metrics"]["open_at_day_end"] is None


def test_round_trips_carry_an_exit_reason(client):
    trips = _run(client, strategy="bracket_breakout", params={"lookback": 5, "atr_period": 5})[
        "round_trips"
    ]
    assert trips
    assert {
        "entry_time", "exit_time", "side", "qty", "entry_price", "exit_price",
        "gross_pnl", "return_pct", "holding_minutes", "exit_reason",
    } == trips[0].keys()
    # A protective exit names the leg that closed it; the engine's fill
    # records name nothing else, so any other exit is None.
    assert {t["exit_reason"] for t in trips} >= {"stop", "target"}


@pytest.mark.parametrize("strategy", ["sma_cross", "bracket_breakout"])
def test_square_off_leaves_nothing_open(client, strategy):
    params = {"lookback": 5, "atr_period": 5} if strategy == "bracket_breakout" else {}
    result = _run(client, strategy=strategy, params={**params, "square_off_time": "15:00"})
    assert result["round_trips"]
    for t in result["round_trips"]:
        entry, exit_ = _ist(t["entry_time"]), _ist(t["exit_time"])
        assert exit_.date() == entry.date()
        assert (exit_.hour, exit_.minute) <= _CLOSE_AT
    assert result["metrics"]["open_at_day_end"] == 0
    # Review focus: no leg of a bracket fills after the square-off exit.
    fill_clocks = [(_ist(f["time"]).hour, _ist(f["time"]).minute) for f in result["trades"]]
    assert all(clock <= _CLOSE_AT for clock in fill_clocks)


def test_bad_square_off_time_is_422(client):
    for bad in ("3pm", "25:00", "15:30"):
        resp = client.post(
            "/api/research/runs",
            json={
                "universe": ["NSE:ZZWAVE"],
                "strategy": {"id": "sma_cross", "params": {"square_off_time": bad}},
                "interval": "5m",
            },
        )
        assert resp.status_code == 422, bad


def test_square_off_on_a_daily_run_is_422(client):
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": ["NSE:ZZWAVE"],
            "strategy": {"id": "sma_cross", "params": {"square_off_time": "15:00"}},
            "interval": "D",
        },
    )
    assert resp.status_code == 422


def test_no_trades_gives_null_trade_metrics(client):
    metrics = _run(client, symbol="ZZFLAT")["metrics"]
    assert metrics["num_round_trips"] == 0
    assert metrics["win_rate"] is None


def test_without_square_off_the_payload_is_unchanged_in_old_keys(client):
    result = _run(client)
    assert _OLD_METRIC_KEYS <= result["metrics"].keys()
    assert result["metrics"]["num_trades"] == len(
        [t for t in result["trades"] if not t["rejected"]]
    )
    assert set(result) >= {"metrics", "equity_curve", "trades", "round_trips", "benchmark_curve"}
