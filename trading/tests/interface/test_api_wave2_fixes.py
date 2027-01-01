"""Wave 2 API regressions: screener look-ahead, equity-curve alignment,
cancel under replay, portfolio date alignment. No broker, no real lake."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces import backtest_support  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.lake.intraday import (  # noqa: E402
    build_intraday_screener_ctes,
    run_intraday_screener_run,
)
from tradex_interfaces.lake.intraday_backtest import (  # noqa: E402
    run_intraday_screener_backtest,
)
from tradex_interfaces.lake.simulator import align_equity_curves  # noqa: E402


# (1) screener -------------------------------------------------------------
def _lake_frame(candles):
    """The rows ``ParquetStorage.read`` would return for *candles*."""
    import pandas as pd
    from tradex_market_data.parquet_storage import _BASE_COLUMNS

    rows = [
        {
            "symbol": c.instrument.symbol,
            "exchange": "NSE",
            "kind": "equity",
            "timeframe": "1m",
            "timestamp": c.timestamp,
            "open": float(c.ohlc.open.value),
            "high": float(c.ohlc.high.value),
            "low": float(c.ohlc.low.value),
            "close": float(c.ohlc.close.value),
            "volume": int(c.volume.value),
        }
        for c in candles
    ]
    return pd.DataFrame(rows, columns=_BASE_COLUMNS)


def test_entry_on_the_scan_bar_is_look_ahead():
    out = run_intraday_screener_backtest(
        {"scan_time": "09:45", "entry_time": "09:45", "exit_time": "15:15"}
    )
    assert out["ok"] is False and out["error"] == "look_ahead_bias"


@pytest.mark.parametrize(
    "runner", [run_intraday_screener_backtest, run_intraday_screener_run]
)
def test_unknown_rank_by_is_an_error_not_rel_vol(runner):
    out = runner({"rank_by": "bogus"})
    assert out["ok"] is False and out["error"] == "invalid_rank_by"


@pytest.mark.parametrize("rank_by", ["rel_vol", "pre_ret", "gap_pct"])
@pytest.mark.parametrize("direction", ["long", "short"])
def test_day_rank_ordering_ends_in_symbol(rank_by, direction):
    sql = build_intraday_screener_ctes(
        scan_time="09:45", vol_lookback_days=5, above_sma_days=None,
        gap_min_pct=None, gap_max_pct=None, pre_ret_min_pct=None,
        pre_ret_max_pct=None, rel_vol_min=None, close_pos_min=None,
        min_price=50, max_price=None, direction=direction, rank_by=rank_by,
    )
    assert "ORDER BY" in sql and ", symbol ASC) AS day_rank" in sql



def test_relative_volume_takes_an_upper_limit_too():
    def sql(**extra):
        return build_intraday_screener_ctes(
            scan_time="09:45", vol_lookback_days=5, above_sma_days=None,
            gap_min_pct=None, gap_max_pct=None, pre_ret_min_pct=None,
            pre_ret_max_pct=None, rel_vol_min=2, close_pos_min=None,
            min_price=50, max_price=None, direction="long", rank_by="rel_vol", **extra,
        )

    assert "rel_vol >= 2.0" in sql(rel_vol_max=10) and "rel_vol <= 10.0" in sql(rel_vol_max=10)
    assert "rel_vol <=" not in sql()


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
    monkeypatch.setattr(
        "tradex_interfaces.backtest_support.backtest_candles", lambda *a, **k: candles
    )
    client = TestClient(create_app(session=None))
    r = client.post(
        "/api/analytics/backtest",
        json={"exchange": "NSE", "symbol": "RELIANCE", "interval": "D",
              "from": 1780262400, "to": 1784496000, "strategy": "sma_cross"},
    )
    assert r.status_code == 200, r.text
    times = [p["time"] for p in r.json()["equity_curve"]]
    start, end = chart._window(1780262400, 1784496000)
    windowed = [c for c in candles if start <= c.timestamp <= end]
    assert times == [backtest_support.ist_to_utc_seconds(c.timestamp) for c in windowed]


# (3) orders under an active replay run -------------------------------------
# W3D T5: the process-wide ReplayGuard is gone. A replay *run* is scoped to
# its own WS connection and never blocks the bound paper/live session, so
# submit/modify/cancel all pass while a run is active on another connection.
# (A session whose own mode is "replay" is still blocked by the retained
# mode check in orders.py — that contract lives in test_replay_order_gate.py.)
class _OID:
    def __init__(self, value):
        self.value = value

    def __str__(self):
        return self.value


class _Status:
    value = "ACK"


class _Receipt:
    message = "submitted"
    status = _Status()
    order_id = _OID("abc")


class _Order:
    order_id = _OID("abc")
    status = _Status()
    price = None
    quantity = None
    side = None
    order_type = None
    time_in_force = None
    trigger_price = None
    product_type = None
    stop_loss_price = None
    target_price = None
    trailing_jump = None

    def __init__(self):
        from tradex_domain.instruments import Equity

        self.instrument = Equity.of("NSE", "RELIANCE")


class _FakeEngine:
    """Engine surface the order routes touch; records every call."""

    def __init__(self):
        self.calls = []

    def orders_allowed(self):
        from tradex_execution.engine import OrderGate

        return OrderGate(True, None)

    def submit(self, request):
        self.calls.append("submit")
        return _Receipt()

    def modify(self, order_id, request):
        self.calls.append("modify")
        return _Order()

    def cancel(self, order_id, correlation_id=None):
        self.calls.append("cancel")
        return _Order()

    def get_order(self, order_id):
        return _Order()


def _patch_replay_lake(monkeypatch):
    """Fake datalake with a few M1 candles so a WS replay run can start."""
    from datetime import datetime, timedelta

    import tradex_market_data.parquet_storage as parquet_storage
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    instrument = Equity.of("NSE", "TEST")
    start = datetime(2026, 1, 5, 9, 15)
    candles = [
        Candle(
            instrument=instrument,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("100")),
                high=Price(Decimal("101")),
                low=Price(Decimal("99")),
                close=Price(Decimal("100")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=start + timedelta(minutes=i),
        )
        for i in range(5)
    ]

    class _Store:
        def __init__(self, _base_path, **_kwargs):
            pass

        def read(self, *_args, **_kwargs):
            return _lake_frame(candles)

        def date_range(self, _symbol):
            return (candles[0].timestamp, candles[-1].timestamp)

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _Store)


class _active_replay:
    """A paper-session app with a paused replay run live on a WS connection.

    HTTP calls made through ``client`` while the context is open happen
    *during* the active run — the premise the old guard-acquire built.
    """

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch

    def __enter__(self):
        from tradex_reactive.bus import ReactiveBus

        _patch_replay_lake(self.monkeypatch)
        session = MagicMock()
        session.state = "READY"
        session.mode = "paper"
        session.bus = ReactiveBus()
        session.market_feed = None
        session.engine = _FakeEngine()
        self.session = session
        self.client = TestClient(create_app(session=session))
        self._ws_context = self.client.websocket_connect("/api/stream")
        self.ws = self._ws_context.__enter__()
        self.ws._receive_timeout = 8
        self.ws.send_json({
            "type": "replay-start",
            "instrument": "NSE:TEST",
            "interval": "1m",
            "ticks_per_bar": 2,
            "paused": True,
        })
        import time

        deadline = time.monotonic() + 5
        started = None
        while time.monotonic() < deadline:
            msg = self.ws.receive_json()
            if msg["type"] == "replay-started":
                started = msg
                break
            if msg["type"] == "replay-error":
                break
        assert started is not None, "replay run did not start"
        return self.client

    def __exit__(self, *exc):
        self.ws.send_json({"type": "replay-stop"})
        import time

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if self.ws.receive_json()["type"] == "replay-stopped":
                    break
            except Exception:
                break
        self._ws_context.__exit__(None, None, None)
        self.client.close()
        return False


def test_cancel_is_not_blocked_by_an_active_replay_run(monkeypatch):
    with _active_replay(monkeypatch) as c:
        r = c.delete("/api/orders/abc", headers={"Idempotency-Key": "k1"})
        assert r.status_code == 200, r.text


def test_submit_and_modify_not_blocked_by_active_replay_run(monkeypatch):
    with _active_replay(monkeypatch) as c:
        r = c.post(
            "/api/orders",
            json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
            headers={"Idempotency-Key": "k2"},
        )
        assert r.status_code == 200, r.text
        r = c.put("/api/orders/abc", json={"quantity": 2}, headers={"Idempotency-Key": "k3"})
        assert r.status_code == 200, r.text


# (4) portfolio alignment ---------------------------------------------------
def _curve(times):
    return [{"time": t, "value": 100.0} for t in times]


def test_portfolio_with_different_dates_is_aligned_by_date():
    a = list(range(1, 21))
    b = a[5:]  # B starts 5 sessions later; tail positions match, dates are shared
    out = align_equity_curves({"A": _curve(a), "B": _curve(b)})
    assert [p["time"] for p in out] == b


def test_portfolio_with_gapped_dates_uses_only_common_dates():
    a = list(range(1, 21))
    b = [d for d in a if d != 10]
    out = align_equity_curves({"A": _curve(a), "B": _curve(b)})
    assert 10 not in [p["time"] for p in out]
    assert len(out) == 19
