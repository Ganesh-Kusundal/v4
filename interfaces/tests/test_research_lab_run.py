"""Backtesting Lab: the research run reports standard numbers and honours square-off.

A scratch lake (``TRADEX_DATALAKE_ROOT``) holds two 1-minute sessions of a sine
price for ``ZZWAVE`` (both strategies trade it) and a flat one for ``ZZFLAT``.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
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


def _step(minute: int, *, after: float) -> float:
    step = minute // 5
    return 1000.0 if step < 40 else 1010.0 if step < 46 else after


def _frame(symbol: str, price: Any, minutes: tuple[int, int] = (375, 375)) -> pd.DataFrame:
    rows = []
    for day_no, day in enumerate(_DAYS):
        for minute in range(minutes[day_no]):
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
    # A steady climb whose first session stops at 14:00 (285 bars), before any square-off
    # trigger: the long taken on the way up rides overnight.
    writer.upsert(_frame("ZZCLIMB", lambda i: 1000.0 + max(0, i // 5 - 20), minutes=(285, 375)))
    # Flat, a breakout bar, then a step to a level far past the stop or the target
    # (5-minute steps: i // 5), so bracket_breakout's first trip ends on that leg.
    writer.upsert(_frame("ZZSTOP", lambda i: _step(i, after=960.0)))
    writer.upsert(_frame("ZZTARGET", lambda i: _step(i, after=1060.0)))
    for symbol in ("ZZSQSTOP", "ZZSQTARGET"):
        writer.upsert(_bracket_trigger_frame(symbol))


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_research_router())
    return TestClient(app)


def _epoch(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time(), tzinfo=IST_ZONE).timestamp())

def _bracket_trigger_frame(symbol: str) -> pd.DataFrame:
    """One session of 5m bars with a bracket entry and a trigger-bar level hit.

    Bars 0-19 hold at 1000, bar 20 breaks out closing at 1010 (stop 1006.4,
    target 1017.2 with stop_atr=1, reward=2), bars 21-67 hold inside both
    levels, and bar 68 is 14:55 — the square-off trigger bar — which pierces
    the stop for ``ZZSQSTOP`` and the target for ``ZZSQTARGET``.
    """
    rows = []
    day = _DAYS[0]
    for i in range(69):
        if i < 20:
            o, h, low, c = 1000.0, 1001.0, 999.0, 1000.0
        elif i == 20:
            o, h, low, c = 1000.0, 1010.0, 1000.0, 1010.0
        elif i < 68:
            o, h, low, c = 1010.0, 1010.5, 1009.5, 1010.0
        elif symbol == "ZZSQSTOP":
            o, h, low, c = 1010.0, 1011.0, 1000.0, 1001.0
        else:
            o, h, low, c = 1010.0, 1022.0, 1009.0, 1021.0
        rows.append(
            {
                "symbol": symbol, "exchange": "NSE", "kind": "equity", "timeframe": "1m",
                "timestamp": datetime.combine(day, datetime.min.time())
                + timedelta(hours=9, minutes=15 + 5 * i),
                "open": o, "high": h, "low": low, "close": c, "volume": 1000,
            }
        )
    return pd.DataFrame(rows)




def _run(
    client: TestClient, symbol="ZZWAVE", strategy="sma_cross", params=None, **extra: Any
) -> dict[str, Any]:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": [f"NSE:{symbol}"],
            "strategy": {"id": strategy, "params": params or {}},
            "initial_capital": 100000,
            "interval": "5m",
            "from": _epoch(_DAYS[0]),
            "to": _epoch(_DAYS[1] + timedelta(days=1)),
            **extra,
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


def _without_drawdown(curve: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in p.items() if k != "drawdown"} for p in curve]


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


_BRACKET = {"lookback": 5, "atr_period": 5}


@pytest.mark.parametrize(("symbol", "reason"), [("ZZSTOP", "stop"), ("ZZTARGET", "target")])
def test_a_protective_exit_is_named_by_its_leg(client, symbol, reason):
    trips = _run(client, symbol=symbol, strategy="bracket_breakout", params=_BRACKET)["round_trips"]
    assert trips[0]["exit_reason"] == reason
    assert {
        "entry_time", "exit_time", "side", "qty", "entry_price", "exit_price",
        "gross_pnl", "costs", "net_pnl", "return_pct", "holding_minutes", "exit_reason",
        "instrument",
    } == trips[0].keys()
    assert trips[0]["instrument"] == f"NSE:{symbol}"


def test_a_signal_exit_carries_the_signals_reason(client):
    trips = _run(client)["round_trips"]
    assert trips[0]["side"] == "LONG"
    assert trips[0]["exit_reason"] == "sma_cross_down"


@pytest.mark.parametrize("strategy", ["sma_cross", "bracket_breakout"])
def test_square_off_leaves_nothing_open(client, strategy):
    params = _BRACKET if strategy == "bracket_breakout" else {}
    result = _run(client, strategy=strategy, params={**params, "square_off_time": "15:00"})
    assert result["round_trips"]
    for t in result["round_trips"]:
        assert _ist(t["exit_time"]).date() == _ist(t["entry_time"]).date()
    assert result["metrics"]["open_at_day_end"] == 0

    def clock(seconds: int) -> tuple[int, int]:
        return _ist(seconds).hour, _ist(seconds).minute

    closing = [t for t in result["round_trips"] if clock(t["exit_time"]) >= _CLOSE_AT]
    assert closing and all(t["exit_reason"] == "square_off" for t in closing)
    # The exit is capped at the order ceiling (94530dc7), so a larger position
    # is closed over later bars: sma_cross ends day 2 short 102 against a
    # ceiling of 101. The square-off still starts on time each day...
    first_exit: dict[date, int] = {}
    for f in result["trades"]:
        if f["reason"] == "square_off":
            first_exit.setdefault(_ist(f["time"]).date(), f["time"])
    assert first_exit and all(clock(when) <= _CLOSE_AT for when in first_exit.values())
    # ...and nothing else fills after it: no entry and no leg of a bracket.
    late = [f for f in result["trades"] if clock(f["time"]) > _CLOSE_AT]
    assert all(f["reason"] == "square_off" for f in late)


@pytest.mark.parametrize(("symbol", "reason"), [("ZZSQSTOP", "stop"), ("ZZSQTARGET", "target")])
def test_a_protective_exit_on_the_trigger_bar_does_not_also_square_off(client, symbol, reason):
    params = {**_BRACKET, "stop_atr": 1.0, "reward": 2.0, "square_off_time": "15:00"}
    result = _run(client, symbol=symbol, strategy="bracket_breakout", params=params)
    assert result["metrics"]["open_at_day_end"] == 0
    assert result["metrics"]["square_off_unfilled"] == 0
    assert result["metrics"]["square_off_missing_bar"] == 0
    assert result["metrics"]["square_off_reason"] is None
    assert len(result["round_trips"]) == 1
    assert result["round_trips"][0]["exit_reason"] == reason
    fills = [t for t in result["trades"] if not t["rejected"]]
    assert [t["side"] for t in fills] == ["BUY", "SELL"]
    assert fills[0]["qty"] == fills[1]["qty"]
    assert (_ist(fills[1]["time"]).hour, _ist(fills[1]["time"]).minute) == (14, 55)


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


def test_a_position_that_rides_overnight_is_counted(client):
    result = _run(client, symbol="ZZCLIMB", params={"square_off_time": "15:00"})
    # Day 1 ends at 14:00 holding the long; day 2 is squared off at 15:00.
    assert result["metrics"]["open_at_day_end"] == 1
    assert result["metrics"]["square_off_unfilled"] == 0
    assert result["metrics"]["square_off_missing_bar"] == 1
    assert result["metrics"]["square_off_reason"] == "missing_trigger_bar"
    assert _ist(result["round_trips"][-1]["exit_time"]).date() == _DAYS[1]


def test_chart_and_research_agree_on_the_in_window_run():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from tradex_interfaces.routes.chart import create_chart_router

    app = FastAPI()
    app.include_router(create_chart_router(None))
    app.include_router(create_research_router())
    client = TestClient(app)

    params = {"fast": 5, "slow": 20}
    researched = _run(client, symbol="ZZWAVE", strategy="sma_cross", params=params)
    resp = client.post(
        "/api/analytics/backtest",
        json={
            "exchange": "NSE",
            "symbol": "ZZWAVE",
            "interval": "5m",
            "strategy": "sma_cross",
            "params": params,
            "initial_capital": 100000,
            "from": _epoch(_DAYS[0]),
            "to": _epoch(_DAYS[1] + timedelta(days=1)),
        },
    )
    assert resp.status_code == 200, resp.text
    chart = resp.json()
    # The old chart contract is unchanged: these keys and no research report.
    assert {"metrics", "equity_curve", "trades"} <= set(chart)
    assert not {"round_trips", "benchmark_curve", "source"} & set(chart)
    for key in _OLD_METRIC_KEYS:
        assert chart["metrics"][key] == pytest.approx(researched["metrics"][key]), key
    assert chart["equity_curve"] == _without_drawdown(researched["equity_curve"])
    assert chart["trades"] == researched["trades"]


def test_report_keys_leave_the_old_payload_untouched():
    from tradex_interfaces import backtest_support
    from tradex_interfaces.routes import chart

    instrument = chart._resolve_instrument("NSE", "ZZWAVE")
    tf = chart.INTERVAL_TIMEFRAME["5m"]
    candles = backtest_support.backtest_candles(
        instrument, tf, datetime.combine(_DAYS[0], datetime.min.time()),
        datetime.combine(_DAYS[1] + timedelta(days=1), datetime.min.time()),
    )
    strategy = backtest_support.build_strategy("sma_cross", instrument, {})
    result = backtest_support.backtest_engine(100000).run(strategy, candles)

    plain = backtest_support.backtest_driver_payload(result, candles)
    reported = backtest_support.backtest_driver_payload(
        result, candles, report=True, initial_capital=100000
    )

    assert set(plain) == {"metrics", "equity_curve", "trades"}
    assert reported["metrics"].keys() > plain["metrics"].keys()
    assert {k: reported["metrics"][k] for k in plain["metrics"]} == plain["metrics"]
    assert _without_drawdown(reported["equity_curve"]) == plain["equity_curve"]
    assert reported["trades"] == plain["trades"]
    assert plain["metrics"]["num_trades"] > 0


def test_report_figures_on_a_hand_computed_run():
    from tradex_interfaces.backtest_support import backtest_driver_payload

    def candle(when: datetime, close: str) -> Any:
        price = SimpleNamespace(value=Decimal(close))
        return SimpleNamespace(timestamp=when, ohlc=SimpleNamespace(close=price))

    candles = [
        candle(datetime(2026, 1, 1, 10), "100"),
        candle(datetime(2026, 2, 1, 10), "110"),
        candle(datetime(2026, 4, 2, 10), "121"),  # 91 days after the first
    ]
    result = SimpleNamespace(
        equity_curve=[5000.0, 5000.0, 5250.0, 5500.0],  # seed, then one mark per candle
        total_return=0.1, sharpe=0.0, max_drawdown=0.0, num_trades=0, num_rejected=0,
        num_unfilled=0, total_fees=0.0, fills=[], volatility=0.0, sortino=0.0, calmar=0.0,
        exposure=0.0,
    )
    reported = backtest_driver_payload(result, candles, report=True, initial_capital=5000)
    metrics = reported["metrics"]
    assert metrics["net_profit"] == 500.0
    assert metrics["benchmark_return"] == pytest.approx(0.21)
    assert metrics["cagr"] == pytest.approx(1.1 ** (365 / 91) - 1)

    # The stated capital, not the seed, is what net profit is measured from.
    stated = backtest_driver_payload(result, candles, report=True, initial_capital=4000)
    assert stated["metrics"]["net_profit"] == 1500.0
    assert [p["value"] for p in stated["benchmark_curve"]] == pytest.approx([4000, 4400, 4840])
    # With none stated, the seed is the capital.
    assert backtest_driver_payload(result, candles, report=True)["metrics"]["net_profit"] == 500.0


def test_run_carries_its_metadata_drawdown_and_no_intraday_cagr(client):
    result = _run(client)
    assert result["source"] == "datalake"
    assert result["fill_model"] == "simulated"
    assert result["square_off_applied"] is False
    assert result["bars_used"] == len(result["equity_curve"]) > 0
    assert result["metrics"]["cagr"] is None  # 5m run: never annualised
    assert all(p["drawdown"] <= 0 for p in result["equity_curve"] + result["benchmark_curve"])
    episodes = result["drawdown_episodes"]
    assert episodes["available"] is True and episodes["total"] == len(episodes["items"])
    deepest = min(p["drawdown"] for p in result["equity_curve"])
    assert (episodes["items"][0]["depth"] if episodes["items"] else 0) == pytest.approx(-deepest)
    assert _run(client, params={"square_off_time": "15:00"})["square_off_applied"] is True


_NO_LIMITS = {
    "max_order_value": -1,
    "max_position_value": -1,
    "max_orders_per_minute": -1,
    "max_daily_loss_amt": -1,
    "max_drawdown_pct": -1,
}


def test_sizing_caps_the_order_a_backtest_places(client):
    default = _run(client)
    capped = _run(client, sizing={"max_order_value": 10_000})
    assert default["trades"] and capped["trades"]
    assert all(f["qty"] * f["price"] <= 10_000 for f in capped["trades"] if not f["rejected"])
    assert max(f["qty"] for f in capped["trades"]) < max(f["qty"] for f in default["trades"])


def test_a_risk_limit_refuses_orders_in_a_backtest(client):
    blocked = _run(client, risk={**_NO_LIMITS, "max_order_value": 1})
    assert not [f for f in blocked["trades"] if not f["rejected"]]
    # All-unbounded limits are the default: the run is the unrestricted one.
    assert _run(client, risk=_NO_LIMITS)["trades"] == _run(client)["trades"]


@pytest.mark.parametrize(("extra", "named"), [
    ({"fill_model": "x"}, "fill_model"),
    ({"sizing": {"risk_pct": 1}}, "risk_pct"),
    ({"universe": ["NSE:A", "NSE:B"]}, "one symbol"),
    ({"risk": {"max_daily_los_amt": 1}}, "unknown limit"),
    ({"risk": {"max_order_value": -5}}, "max_order_value"),
    ({"risk": {"max_drawdown_pct": "NaN"}}, "max_drawdown_pct"),
    ({"risk": {"max_position_value": "Infinity"}}, "max_position_value"),
    ({"risk": {"max_orders_per_minute": -2}}, "max_orders_per_minute"),
    ({"risk": {"max_mark_age_seconds": "NaN"}}, "max_mark_age_seconds"),
    ({"risk": {"max_mark_age_seconds": -1}}, "max_mark_age_seconds"),
    ({"sizing": {"risk_fraction": 1.01}}, "risk_fraction"),
])
def test_a_plan_with_ignored_settings_is_422(client, extra, named):
    resp = client.post(
        "/api/research/runs",
        json={"universe": ["NSE:ZZWAVE"], "strategy": {"id": "sma_cross", "params": {}}, **extra},
    )
    assert resp.status_code == 422, resp.text
    assert named in resp.text


def test_one_risk_limit_may_be_set_on_its_own(client):
    # The Lab sends only the limits its user filled in; the rest stay unbounded.
    blocked = _run(client, risk={"max_order_value": 1})
    assert blocked["trades"] and not [f for f in blocked["trades"] if not f["rejected"]]


def test_the_stress_fill_model_changes_a_stopped_out_run(client):
    stressed, plain = (
        _run(
            client, symbol="ZZSQSTOP", strategy="bracket_breakout",
            params={**_BRACKET, "stop_atr": 1.0, "reward": 2.0}, fill_model=m,
        )
        for m in ("stress", "simulated")
    )
    assert stressed["fill_model"] == "stress"
    assert stressed["round_trips"][0]["exit_price"] < plain["round_trips"][0]["exit_price"]
