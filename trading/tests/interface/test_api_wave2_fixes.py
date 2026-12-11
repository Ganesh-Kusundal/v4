"""Wave 2 API regressions: screener look-ahead, equity-curve alignment,
cancel under replay, portfolio date alignment. No broker, no real lake."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import lake_query  # noqa: E402
from tradex_interfaces.routes.lake_simulator import simulate_portfolio  # noqa: E402


# (1) screener -------------------------------------------------------------
def test_entry_on_the_scan_bar_is_look_ahead():
    out = lake_query._run_backtest_intraday_screener(
        {"scan_time": "09:45", "entry_time": "09:45", "exit_time": "15:15"}
    )
    assert out["ok"] is False and out["error"] == "look_ahead_bias"


@pytest.mark.parametrize(
    "runner", [lake_query._run_backtest_intraday_screener, lake_query._run_run_intraday_screener]
)
def test_unknown_rank_by_is_an_error_not_rel_vol(runner):
    out = runner({"rank_by": "bogus"})
    assert out["ok"] is False and out["error"] == "invalid_rank_by"


@pytest.mark.parametrize("rank_by", ["rel_vol", "pre_ret", "gap_pct"])
@pytest.mark.parametrize("direction", ["long", "short"])
def test_day_rank_ordering_ends_in_symbol(rank_by, direction):
    sql = lake_query._build_intraday_screener_ctes(
        scan_time="09:45", vol_lookback_days=5, above_sma_days=None,
        gap_min_pct=None, gap_max_pct=None, pre_ret_min_pct=None,
        pre_ret_max_pct=None, rel_vol_min=None, close_pos_min=None,
        min_price=50, max_price=None, direction=direction, rank_by=rank_by,
    )
    assert "ORDER BY" in sql and ", symbol ASC) AS day_rank" in sql


# (2) equity curve ----------------------------------------------------------
def test_equity_curve_rides_candle_times_without_duplicate_tail(monkeypatch):
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity
    from tradex_interfaces.routes import chart

    inst = Equity.of("NSE", "RELIANCE")
    t0 = datetime(2026, 6, 1)
    candles = []
    for i in range(60):
        px = Decimal(100 + (10 if (i // 8) % 2 else 0) + i % 3)
        candles.append(
            Candle(
                instrument=inst, timeframe=Timeframe.D1,
                ohlc=OHLC(open=Price(value=px), high=Price(value=px + 1),
                          low=Price(value=px - 1), close=Price(value=px)),
                volume=Quantity(value=Decimal(1000)), timestamp=t0 + timedelta(days=i),
            )
        )
    monkeypatch.setattr(chart, "_backtest_candles", lambda *a, **k: candles)
    client = TestClient(create_app(session=None))
    r = client.post(
        "/api/charts/backtest",
        json={"exchange": "NSE", "symbol": "RELIANCE", "interval": "D",
              "from": 1780262400, "to": 1784496000, "strategy": "sma_cross"},
    )
    assert r.status_code == 200, r.text
    times = [p["time"] for p in r.json()["equity_curve"]]
    assert times == [chart._ist_to_utc_seconds(c.timestamp) for c in candles]


# (3) cancel under replay ----------------------------------------------------
def _app_with_active_replay():
    session = MagicMock()
    session.state = "READY"
    session.mode = "paper"
    session.engine = MagicMock()
    app = create_app(session=session)
    app.state.replay_guard.acquire("run-1")
    return TestClient(app)


def test_cancel_is_not_blocked_by_an_active_replay_run():
    r = _app_with_active_replay().delete("/orders/abc", headers={"Idempotency-Key": "k1"})
    assert r.status_code != 422, r.text


def test_submit_and_modify_stay_blocked_during_replay():
    c = _app_with_active_replay()
    r = c.post("/orders", json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
               headers={"Idempotency-Key": "k2"})
    assert r.status_code == 422
    r = c.put("/orders/abc", json={"quantity": 2}, headers={"Idempotency-Key": "k3"})
    assert r.status_code == 422


# (4) portfolio alignment ---------------------------------------------------
def _bars(days):
    return [{"time": d, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0 + i, "volume": 1}
            for i, d in enumerate(days)]


def test_portfolio_with_different_dates_is_aligned_by_date():
    a = [f"2026-01-{d:02d}" for d in range(1, 21)]
    b = a[5:]  # B starts 5 sessions later; tail positions match, dates are shared
    out = simulate_portfolio({"A": _bars(a), "B": _bars(b)}, ["A", "B"], 3, 5)
    assert [p["time"] for p in out["equity_curve"]] == b


def test_portfolio_with_gapped_dates_uses_only_common_dates():
    a = [f"2026-01-{d:02d}" for d in range(1, 21)]
    b = [d for d in a if d != "2026-01-10"]
    out = simulate_portfolio({"A": _bars(a), "B": _bars(b)}, ["A", "B"], 3, 5)
    assert "2026-01-10" not in [p["time"] for p in out["equity_curve"]]
    assert len(out["equity_curve"]) == 19
