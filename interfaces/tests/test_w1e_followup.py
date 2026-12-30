"""W1E follow-up (wave 1): safety arm-while-tripped 409 (Important fix) and
brief tasks T1–T8. RED-first tests for each; see .superpowers/sdd/W1E-report.md.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------


class _SafetyEngine:
    """Fake W1A engine whose arm_live refuses while tripped (like the real one)."""

    def __init__(self, *, tripped: bool = False, arm_error: Exception | None = None,
                 kill_known: bool = True) -> None:
        self._tripped = tripped
        self._arm_error = arm_error
        self._kill_known = kill_known
        self.live_orders_armed = False
        self.calls: list[str] = []

    @property
    def kill_switch(self):
        return self._tripped if self._kill_known else None

    @property
    def kill_switch_reason(self) -> str:
        return ""

    def orders_allowed(self):
        return SimpleNamespace(
            allowed=not self._tripped, reason="kill_switch_active" if self._tripped else None
        )

    def arm_live(self) -> None:
        self.calls.append("arm_live")
        if self._arm_error is not None:
            raise self._arm_error
        if self._tripped:
            raise RuntimeError(
                "cannot arm live orders while the kill switch is tripped; reset first, then arm"
            )
        self.live_orders_armed = True

    def disarm_live(self) -> None:
        self.calls.append("disarm_live")
        self.live_orders_armed = False

    def reset(self) -> None:
        self.calls.append("reset")
        self._tripped = False

    def trip(self, reason: str = ""):
        self.calls.append("trip")
        self._tripped = True
        return []


class _SafetySession:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.mode = "paper"


def _safety_client(engine) -> TestClient:
    from tradex_interfaces.routes.safety import router

    app = FastAPI()
    app.state.session = _SafetySession(engine)
    app.include_router(router)
    return TestClient(app)


# --------------------------------------------------------------------------
# Important fix — arm while tripped is 409, not 500
# --------------------------------------------------------------------------


def test_safety_arm_while_tripped_is_409():
    engine = _SafetyEngine(tripped=True)
    resp = _safety_client(engine).post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 409, resp.text
    assert "kill" in resp.text.lower()
    assert "reset" in resp.text.lower()


def test_safety_arm_runtime_refusal_is_409():
    """Even when tripped state is not readable, the engine's RuntimeError
    refusal maps to 409 (conflict), not 500."""
    engine = _SafetyEngine(
        tripped=True,
        kill_known=False,
        arm_error=RuntimeError(
            "cannot arm live orders while the kill switch is tripped; reset first, then arm"
        ),
    )
    resp = _safety_client(engine).post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 409, resp.text


def test_safety_arm_other_runtime_error_is_500():
    """Only the documented arm-while-tripped refusal is a conflict."""
    engine = _SafetyEngine(arm_error=RuntimeError("order_rejected_not_durable"))
    resp = _safety_client(engine).post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 500, resp.text


def test_safety_arm_journal_unavailable_is_500():
    from tradex_execution.sqlite_event_store import JournalUnavailable

    engine = _SafetyEngine(arm_error=JournalUnavailable("arm not durably journaled"))
    resp = _safety_client(engine).post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 500, resp.text


# --------------------------------------------------------------------------
# Orders fakes (T1/T2/T6)
# --------------------------------------------------------------------------


class _OrderEngine:
    def __init__(self, *, submit_result=None, submit_error=None, existing=None) -> None:
        self._submit_result = submit_result
        self._submit_error = submit_error
        self._existing = existing
        self.submitted: list = []
        self.modified: list = []

    def submit(self, request):
        self.submitted.append(request)
        if self._submit_error is not None:
            raise self._submit_error
        return self._submit_result

    def get_order(self, order_id):
        return self._existing

    def modify(self, order_id, request):
        self.modified.append((order_id, request))
        return self._existing


class _OrderSession:
    def __init__(self, engine, *, broker=None) -> None:
        self.engine = engine
        self.mode = "paper"
        self.state = "READY"
        self._broker = broker or SimpleNamespace(
            capabilities=SimpleNamespace(supports_super_order=True)
        )
        self.broker = self._broker


def _orders_client(session) -> TestClient:
    from tradex_interfaces.routes.orders import create_orders_router

    app = FastAPI()
    app.state.session = session
    app.include_router(create_orders_router())
    return TestClient(app)


_BRACKET_BODY = {
    "instrument_id": "NSE:RELIANCE",
    "side": "BUY",
    "order_type": "LIMIT",
    "quantity": 1,
    "price": "100",
    "stop_loss_price": "90",
    "target_price": "110",
}


# T1 -----------------------------------------------------------------------


def test_bracket_key_reuse_is_409():
    from tradex_execution.engine import IdempotencyKeyReuseMismatch

    engine = _OrderEngine(
        submit_error=IdempotencyKeyReuseMismatch("key reused with a different request")
    )
    client = _orders_client(_OrderSession(engine))
    resp = client.post(
        "/api/orders/bracket",
        json=_BRACKET_BODY,
        headers={"Idempotency-Key": "w1e-t1"},
    )
    assert resp.status_code == 409, resp.text


# T2 -----------------------------------------------------------------------


def _existing_order():
    from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
    from tradex_domain.execution import Order
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import OrderId, Price, Quantity

    return Order(
        order_id=OrderId(value="o-1"),
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("1")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
    )


class _SearchBroker:
    capabilities = SimpleNamespace(supports_super_order=True)

    def __init__(self, hits) -> None:
        self._hits = hits

    def search(self, symbol):
        return list(self._hits)


def test_modify_rejects_ambiguous_symbol():
    from tradex_domain.instruments import Equity

    # Two distinct instruments answer to the same symbol: picking the first
    # search hit would silently modify against the wrong security.
    broker = _SearchBroker([Equity.of("NSE", "RELIANCE"), Equity.of("BSE", "RELIANCE")])
    engine = _OrderEngine(existing=_existing_order())
    client = _orders_client(_OrderSession(engine, broker=broker))
    resp = client.put(
        "/api/orders/o-1",
        json={"symbol": "RELIANCE", "quantity": 2},
        headers={"Idempotency-Key": "w1e-t2"},
    )
    assert resp.status_code == 422, resp.text
    assert engine.modified == []


def test_modify_resolves_exact_symbol_match():
    from tradex_domain.instruments import Equity

    broker = _SearchBroker([Equity.of("NSE", "RELIANCEH"), Equity.of("NSE", "RELIANCE")])
    engine = _OrderEngine(existing=_existing_order())
    client = _orders_client(_OrderSession(engine, broker=broker))
    resp = client.put(
        "/api/orders/o-1",
        json={"symbol": "RELIANCE", "quantity": 2},
        headers={"Idempotency-Key": "w1e-t2-exact"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "working"
    assert len(engine.modified) == 1


# T6 -----------------------------------------------------------------------


def test_rejected_receipt_is_422():
    from tradex_domain.enums import OrderStatus
    from tradex_domain.execution import OrderReceipt
    from tradex_domain.value_objects import OrderId

    engine = _OrderEngine(
        submit_result=OrderReceipt(
            order_id=OrderId(value="rj-1"),
            status=OrderStatus.REJECTED,
            message="risk_check_failed",
        )
    )
    client = _orders_client(_OrderSession(engine))
    resp = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-t6"},
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    # Typed envelope (core error contract) ...
    assert body["error"]["code"] == "order_rejected"
    assert body["error"]["message"] == "risk_check_failed"
    # ... plus the BFF-compatible order fields.
    assert body["order_id"] == "rj-1"
    assert body["status"] == "rejected"
    assert body["message"] == "risk_check_failed"


def test_rejected_bracket_receipt_is_422():
    from tradex_domain.enums import OrderStatus
    from tradex_domain.execution import OrderReceipt
    from tradex_domain.value_objects import OrderId

    engine = _OrderEngine(
        submit_result=OrderReceipt(
            order_id=OrderId(value="rj-2"),
            status=OrderStatus.REJECTED,
            message="risk_check_failed",
        )
    )
    client = _orders_client(_OrderSession(engine))
    resp = client.post(
        "/api/orders/bracket", json=_BRACKET_BODY, headers={"Idempotency-Key": "w1e-t6b"}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["status"] == "rejected"


# T3 -----------------------------------------------------------------------


def test_backtest_without_bars_is_404(monkeypatch):
    from tradex_interfaces.fastapi_app import create_app
    from tradex_interfaces.routes import chart as chart_route

    monkeypatch.setattr(chart_route, "_backtest_candles", lambda *a, **k: [])
    client = TestClient(create_app(session=None))
    resp = client.post(
        "/api/analytics/backtest",
        json={"exchange": "NSE", "symbol": "RELIANCE", "strategy": "sma_cross"},
    )
    assert resp.status_code == 404, resp.text


# T4 -----------------------------------------------------------------------


_INST = None  # built lazily in _candle (avoid import cost at module import)


def _candle(i: int, price: int):
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    global _INST
    if _INST is None:
        _INST = Equity.of("NSE", "TEST")
    p = Price(Decimal(str(price)))
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(Decimal("1000")),
        timestamp=datetime(2026, 1, 1, 9, 15, tzinfo=UTC) + timedelta(minutes=i),
    )


class _BuyAndHold:
    strategy_id = "hold"
    version = "1.0.0"

    def __init__(self) -> None:
        self._done = False

    @property
    def instruments(self):
        return [_INST.instrument_id] if _INST is not None else []

    def on_start(self, context):
        return None

    def on_stop(self, context):
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill):
        return None

    def on_event(self, event):
        return None

    def on_bar(self, context, candle):
        from tradex_domain.enums import OrderSide
        from tradex_domain.strategy import Signal
        from tradex_domain.value_objects import Quantity

        if self._done:
            return None
        self._done = True
        self.signals = [
            Signal(
                instrument=_INST,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal("10")),
                metadata={},
                timestamp=candle.timestamp,
            )
        ]
        return None


def test_agent_backtest_applies_costs_by_default():
    from tradex_agent.tools import run_backtest

    candles = [_candle(i, p) for i, p in enumerate([100, 100, 120, 90, 130])]
    result = run_backtest(_BuyAndHold(), candles, config={"initial_capital": 100000})
    assert result["metrics"]["total_fees"] > 0


def test_backtest_config_rejects_unknown_keys():
    from pydantic import ValidationError
    from tradex_agent.schemas import validate_backtest_args
    from tradex_agent.tools import run_backtest
    from tradex_interfaces.contracts import BacktestConfig

    with pytest.raises((ValidationError, ValueError)):
        BacktestConfig(bogus_key=1)  # type: ignore[call-arg]

    candles = [_candle(i, 100) for i in range(3)]
    with pytest.raises((ValidationError, ValueError)):
        run_backtest(_BuyAndHold(), candles, config={"bogus_key": 1})

    with pytest.raises(ValueError):
        validate_backtest_args(
            {
                "strategy": "sma_cross",
                "symbol": "RELIANCE",
                "start": "2026-01-01",
                "end": "2026-02-01",
                "config": {"bogus_key": 1},
            }
        )


# T7 -----------------------------------------------------------------------


_SCANNER_AS_OF = "2026-09-30T15:30:00"


def _scanner_client() -> TestClient:
    from tradex_interfaces.fastapi_app import create_app

    return TestClient(create_app(session=None))


def test_scanner_unknown_id_is_4xx():
    resp = _scanner_client().post(
        "/api/analytics/scanner/run", json={"id": "nope_scanner", "as_of": _SCANNER_AS_OF}
    )
    assert resp.status_code == 404, resp.text


def test_scanner_window_out_of_range_is_422():
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "window_days": 4, "as_of": _SCANNER_AS_OF},
    )
    assert resp.status_code == 422, resp.text


def test_scanner_missing_as_of_is_422():
    resp = _scanner_client().post(
        "/api/analytics/scanner/run", json={"id": "momentum_scanner"}
    )
    assert resp.status_code == 422, resp.text


def test_scanner_malformed_as_of_is_422():
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "as_of": "not-a-date"},
    )
    assert resp.status_code == 422, resp.text


def _patch_scanner_run(monkeypatch, error: Exception) -> None:
    from tradex_strategy.core import scanner as scanner_mod

    def _raise(self, definition, **kwargs):
        raise error

    monkeypatch.setattr(scanner_mod.ScannerEngine, "run", _raise)


def test_scanner_clock_refusal_is_422(monkeypatch):
    from tradex_strategy.core.scanner import ScannerClockUnavailableError

    _patch_scanner_run(monkeypatch, ScannerClockUnavailableError("no decision clock"))
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "as_of": _SCANNER_AS_OF},
    )
    assert resp.status_code == 422, resp.text


def test_scanner_rank_refusal_is_422(monkeypatch):
    from tradex_strategy.core.scanner import ScannerRankUnavailableError

    _patch_scanner_run(monkeypatch, ScannerRankUnavailableError("cannot rank"))
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "as_of": _SCANNER_AS_OF},
    )
    assert resp.status_code == 422, resp.text


def test_scanner_data_refusal_is_422(monkeypatch):
    from tradex_strategy.core.scanner import ScannerDataUnavailableError

    _patch_scanner_run(monkeypatch, ScannerDataUnavailableError("no market data"))
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "as_of": _SCANNER_AS_OF},
    )
    assert resp.status_code == 422, resp.text


def test_scanner_provider_construction_failure_is_not_500(monkeypatch):
    import tradex_market_data.market_provider as mp

    class _Boom:
        def __init__(self, *args, **kwargs) -> None:
            raise RuntimeError("provider construction failed")

    monkeypatch.setattr(mp, "BulkPrefetchMarketProvider", _Boom)
    resp = _scanner_client().post(
        "/api/analytics/scanner/run",
        json={"id": "momentum_scanner", "as_of": _SCANNER_AS_OF},
    )
    assert resp.status_code == 502, resp.text


# T8 -----------------------------------------------------------------------


def _seed_intraday_lake(tmp_path: Path, series: dict[str, list[float]]) -> Path:
    """Seed 1-minute bars: one row per day per symbol (day = one bar at 09:15
    plus a 15:00 close bar carrying the day's close), last 20 weekdays."""
    import duckdb

    root = tmp_path / "data"
    ohlcv = root / "ohlcv"
    days: list[object] = []
    day = datetime.now(UTC).date()
    while len(days) < 20:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()

    for symbol, closes in series.items():
        assert len(closes) == len(days)
        rows = []
        for d, close in zip(days, closes):
            for hhmm, px in (((9, 15), close), ((15, 0), close)):
                rows.append(
                    (
                        symbol,
                        datetime.combine(d, time(*hhmm)),
                        px,
                        px,
                        px,
                        px,
                        1000,
                        d.year,
                        d.month,
                    )
                )
        by_month: dict[tuple[int, int], list] = {}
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
                con.executemany(
                    "INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", month_rows
                )
                con.execute(
                    "COPY bars TO ? (FORMAT PARQUET)", [str(month_dir / "data.parquet")]
                )
            finally:
                con.close()
    return root


def test_sql_and_engine_screeners_agree(tmp_path, monkeypatch):
    """SQL screener ordering == engine rule: score DESC, instrument_id ASC.

    AAA and BBB carry identical bars (exact score tie) so the final
    tie-break decides: ``NSE:AAA`` before ``NSE:BBB``. CCC's last-day jump
    gives it the top score. (Pins today's ScannerEngine sort,
    scanner.py:754; W2C T4 re-runs this in wave 2b if the tie-break moves.)
    """
    from tradex_interfaces.lake.intraday import run_intraday_screener

    tied = [100.0] * 19 + [110.0]
    strong = [100.0] * 19 + [130.0]
    root = _seed_intraday_lake(
        tmp_path, {"BBB": tied, "AAA": list(tied), "CCC": strong}
    )
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(root))

    body = run_intraday_screener(limit=10, min_price=5, min_avg_volume=1)
    assert body["ok"] is True, body
    symbols = [r["symbol"] for r in body["rows"]]
    # Engine rule applied to the known fixture scores (CCC > AAA == BBB):
    expected = [
        s
        for s, _ in sorted(
            [("CCC", 30.0), ("AAA", 10.0), ("BBB", 10.0)],
            key=lambda kv: (-kv[1], f"NSE:{kv[0]}"),
        )
    ]
    assert symbols == expected


def _seed_minute_lake(tmp_path: Path, series: dict[str, list[list[tuple]]]) -> Path:
    """Seed minute bars: per symbol, one list of (hhmm, volume) per weekday,
    oldest first, the last list being today's session."""
    import duckdb

    root = tmp_path / "data"
    for symbol, sessions in series.items():
        days: list[object] = []
        day = datetime.now(UTC).date()
        while len(days) < len(sessions):
            if day.weekday() < 5:
                days.append(day)
            day -= timedelta(days=1)
        by_month: dict[tuple[int, int], list] = {}
        for d, bars in zip(reversed(days), sessions):
            for hhmm, volume in bars:
                by_month.setdefault((d.year, d.month), []).append(
                    (symbol, datetime.combine(d, time(*hhmm)), volume)
                )
        for (year, month), rows in by_month.items():
            month_dir = (
                root / "ohlcv" / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}"
            )
            month_dir.mkdir(parents=True, exist_ok=True)
            con = duckdb.connect()
            try:
                con.execute("CREATE TABLE b (symbol VARCHAR, timestamp TIMESTAMP, volume BIGINT)")
                con.executemany("INSERT INTO b VALUES (?, ?, ?)", rows)
                con.execute(
                    "COPY (SELECT symbol, timestamp, 100.0 AS open, 100.0 AS high, "
                    "100.0 AS low, 100.0 AS close, volume FROM b) "
                    f"TO '{month_dir / 'data.parquet'}' (FORMAT PARQUET)"
                )
            finally:
                con.close()
    return root


_MORNING, _LATE = (9, 45), (10, 0)


def _screen(tmp_path, monkeypatch, series, **kwargs) -> dict:
    from tradex_interfaces.lake.intraday import run_intraday_screener

    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(_seed_minute_lake(tmp_path, series)))
    body = run_intraday_screener(10, 5, 50_000, **kwargs)
    assert body["ok"] is True, body
    return body


def _rows(body: dict) -> dict:
    return {r["symbol"]: r for r in body["rows"]}


def test_pace_compares_the_same_minutes(tmp_path, monkeypatch):
    # Day -21 is loud and must fall outside the 20 sessions compared.
    old = [[((10, 0), 900_000)]]
    earlier = [[((10, 0), 100_000), ((10, 1), 10_000_000)]] * 20
    series = {"AAA": old + earlier + [[((10, 0), 200_000)]]}
    row = _rows(_screen(tmp_path, monkeypatch, series))["AAA"]
    assert row["pace_ratio"] == pytest.approx(2.0)
    assert row["pace_method"] == "same-minutes-avg"


def test_pace_uses_each_stocks_own_last_minute(tmp_path, monkeypatch):
    day = [(_MORNING, 100_000), (_LATE, 100_000)]
    series = {
        "AAA": [day] * 17 + [day],
        "BBB": [day] * 17 + [[(_MORNING, 100_000)]],
    }
    rows = _rows(_screen(tmp_path, monkeypatch, series))
    assert rows["AAA"]["pace_ratio"] == pytest.approx(1.0)
    assert rows["BBB"]["pace_ratio"] == pytest.approx(1.0)


def test_pace_is_none_without_earlier_volume(tmp_path, monkeypatch):
    series = {"AAA": [[(_LATE, 0)]] * 17 + [[(_LATE, 500_000)]]}
    row = _rows(_screen(tmp_path, monkeypatch, series, symbols=["AAA"]))["AAA"]
    assert row["pace_ratio"] is None and row["pace_method"] is None


def test_named_stocks_skip_the_list_filters(tmp_path, monkeypatch):
    full = [[(_LATE, 100_000)]] * 18
    series = {
        "M&M": full,
        "BAJAJ-AUTO": full,
        "THIN": [[(_LATE, 10)]] * 18,
        "NEW": [[(_LATE, 100_000)]] * 5,
        "OTHER": full,
    }
    body = _screen(
        tmp_path, monkeypatch, series,
        symbols=["M&M", "BAJAJ-AUTO", "THIN", "NEW", "NOSUCH"],
    )
    rows = _rows(body)
    assert set(rows) == {"M&M", "BAJAJ-AUTO", "THIN", "NEW"}
    assert rows["NEW"]["atr14"] is None and rows["NEW"]["atr_pct"] is None
    assert rows["THIN"]["atr14"] is not None


def test_named_stocks_not_in_the_store_read_nothing(tmp_path, monkeypatch):
    from tradex_interfaces.lake.intraday import run_intraday_screener

    root = _seed_minute_lake(tmp_path, {"AAA": [[(_LATE, 100_000)]] * 18})
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(root))
    body = run_intraday_screener(10, 5, 50_000, symbols=["NOSUCH"])
    assert body["error"] == "no_matching_existing_symbols" and body["rows"] == []


def test_order_by_pace_puts_the_highest_first_and_unknown_last(tmp_path, monkeypatch):
    def stock(before: int, today: int) -> list:
        return [[(_LATE, before)]] * 17 + [[(_LATE, today)]]

    series = {
        "SLOW": stock(100_000, 100_000),
        "FAST": stock(100_000, 300_000),
        "UNKNOWN": stock(0, 900_000),
    }
    body = _screen(
        tmp_path, monkeypatch, series, symbols=list(series), order_by="pace"
    )
    assert [r["symbol"] for r in body["rows"]] == ["FAST", "SLOW", "UNKNOWN"]


def test_pace_leaves_out_sessions_with_nothing_up_to_the_cutoff(tmp_path, monkeypatch):
    # Half the earlier sessions start after today's last minute (no 09:45 bar).
    earlier = [[(_MORNING, 100_000)]] * 10 + [[(_LATE, 100_000)]] * 10
    series = {"AAA": earlier + [[(_MORNING, 200_000)]]}
    row = _rows(_screen(tmp_path, monkeypatch, series))["AAA"]
    assert row["pace_ratio"] == pytest.approx(2.0)


def test_order_by_pace_keeps_stale_stocks_behind_the_newest_day(tmp_path, monkeypatch):
    from tradex_interfaces.lake.intraday import run_intraday_screener

    usual = [[(_LATE, 100_000)]] * 17
    series = {
        "STALE": usual + [[(_LATE, 900_000)], []],
        "SLOW": usual + [[(_LATE, 100_000)]] * 2,
        "FAST": usual + [[(_LATE, 100_000)], [(_LATE, 300_000)]],
    }
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(_seed_minute_lake(tmp_path, series)))
    body = run_intraday_screener(2, 5, 50_000, order_by="pace")
    assert [r["symbol"] for r in body["rows"]] == ["FAST", "SLOW"]


def test_52_week_range_leaves_out_bars_older_than_a_year(tmp_path, monkeypatch):
    import duckdb
    from tradex_interfaces.lake.intraday import run_intraday_screener

    root = _seed_minute_lake(tmp_path, {"AAA": [[(_LATE, 100_000)]] * 18})
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=380)  # 12.5 months
    folder = root / "ohlcv/symbol=AAA" / f"year={old.year}" / f"month={old.month:02d}"
    folder.mkdir(parents=True)
    duckdb.sql(
        f"COPY (SELECT 'AAA' AS symbol, TIMESTAMP '{old:%Y-%m-%d} 10:00:00' AS timestamp, "
        "500.0 AS open, 500.0 AS high, 5.0::DECIMAL(4,1) AS low, 500.0 AS close, "
        "1::BIGINT AS volume) "
        f"TO '{folder / 'data.parquet'}' (FORMAT PARQUET)"
    )
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(root))
    row = _rows(run_intraday_screener(10, 5, 50_000))["AAA"]
    assert (row["high_52w"], row["low_52w"]) == (100.0, 100.0)


def test_intraday_screener_route_upper_cases_names(monkeypatch):
    from tradex_interfaces.routes import lake_query

    seen: list = []

    def fake(*_args, symbols, **_kwargs) -> dict:
        seen.append(symbols)
        return {"ok": False, "error": "empty_datalake"}

    monkeypatch.setattr(
        "tradex_interfaces.lake.intraday.run_intraday_screener", fake
    )
    body = lake_query.LakeIntradayScreenerRequest(symbols=["m&m", "M&M", "aaa"])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    asyncio.run(lake_query.lake_intraday_screener(body, request))
    assert seen == [["AAA", "M&M"]]


@pytest.mark.parametrize("symbols", [[], ["A*"], ["../AAA"], ["A"] * 51])
def test_intraday_screener_rejects_bad_symbol_lists(symbols):
    from pydantic import ValidationError
    from tradex_interfaces.routes.lake_query import LakeIntradayScreenerRequest

    with pytest.raises(ValidationError):
        LakeIntradayScreenerRequest(symbols=symbols)


# T5 -----------------------------------------------------------------------


# T5 fix landed in wave 3c (W3D T4, dc90189d): marker removed by INT at merge.
def test_t5_snapshot_does_not_write_paper_quotes():
    import re
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "src/tradex_interfaces/routes/stream.py"
    ).read_text()
    snapshot_body = src.split("async def _snapshot", 1)[1].split("def _on_quote", 1)[0]
    assert not re.search(r"broker\.set_quote\(", snapshot_body)


# B6: one day change, from the exchange's official previous close -------------

_TODAY = datetime(2026, 12, 24).date()


def _lake_row(**kwargs) -> dict:
    return {
        "symbol": "AAA", "last_date": "2026-12-24", "last_open": 1005.0,
        "last_close": 990.0, "prev_close": 1003.3, "day_change_pct": -1.33,
        "gap_pct": 0.17, **kwargs,
    }


def test_official_close_replaces_the_last_bar():
    from tradex_interfaces.lake.intraday import with_official_change

    lake_row = _lake_row()
    [row] = with_official_change([lake_row], {"NSE:AAA": {"prev_close": 1000.0}}, _TODAY)
    assert row["prev_close"] == 1000
    assert row["day_change_pct"] == pytest.approx(-1.0)
    assert row["gap_pct"] == pytest.approx(0.5)
    assert row["change_basis"] == "official"
    assert lake_row["prev_close"] == 1003.3  # the cached row is not touched
    assert "change_basis" not in lake_row


def test_a_row_from_an_earlier_day_keeps_its_own_change():
    from tradex_interfaces.lake.intraday import with_official_change

    old = _lake_row(last_date="2026-12-23")
    [row] = with_official_change([old], {"NSE:AAA": {"prev_close": 1000.0}}, _TODAY)
    assert row == {**old, "change_basis": "last_bar"}


@pytest.mark.parametrize(
    "quotes", [{}, {"NSE:AAA": {"prev_close": None}}, {"NSE:AAA": {"prev_close": 0.0}}]
)
def test_a_missing_or_zero_official_close_keeps_the_row(quotes):
    from tradex_interfaces.lake.intraday import with_official_change

    [row] = with_official_change([_lake_row()], quotes, _TODAY)
    assert row == _lake_row(change_basis="last_bar")


def _screener_post(monkeypatch, quotes) -> "object":
    from tradex_domain.market_calendar import IST
    from tradex_interfaces.fastapi_app import create_app
    from tradex_interfaces.lake import store as lake_store
    from tradex_interfaces.routes import lake_query

    today = datetime.now(IST).date().isoformat()
    result = {
        "ok": True, "source": "datalake", "universe_count": 1, "evaluated_symbols": 1,
        "advances": 0, "declines": 1, "above_sma20_count": 0, "pct_above_sma20": 0.0,
        "lagging_symbols_count": 0, "data_max_date": today,
        "expected_last_closed_date": today, "has_gap": False,
        "rows": [_lake_row(last_date=today)],
    }
    monkeypatch.setattr(
        "tradex_interfaces.lake.intraday.run_intraday_screener",
        lambda *a, **k: result,
    )
    lake_store.invalidate_lake_cache()
    app = create_app()
    app.state.quotes = SimpleNamespace(quotes=quotes)
    try:
        return TestClient(app).post("/api/lake/intraday-screener", json={})
    finally:
        lake_store.invalidate_lake_cache()


def _epoch_ms(ago: timedelta) -> int:
    return int((datetime.now(UTC) - ago).timestamp() * 1000)


def test_screener_uses_the_official_close(monkeypatch):
    def quotes(ids, **kwargs):
        assert ids == ["NSE:AAA"] and kwargs == {"max_age_seconds": 900}
        quote = {"prev_close": 1000.0, "ts": _epoch_ms(timedelta())}
        return {"quotes": {"NSE:AAA": quote}, "errors": {}}

    [row] = _screener_post(monkeypatch, quotes).json()["rows"]
    assert (row["prev_close"], row["change_basis"]) == (1000.0, "official")


@pytest.mark.parametrize("stamp", [{"ts": _epoch_ms(timedelta(days=1))}, {"ts": None}, {}])
def test_screener_ignores_a_quote_that_is_not_from_today(monkeypatch, stamp):
    def quotes(ids, **kwargs):
        return {"quotes": {"NSE:AAA": {"prev_close": 900.0, **stamp}}, "errors": {}}

    [row] = _screener_post(monkeypatch, quotes).json()["rows"]
    assert (row["prev_close"], row["change_basis"]) == (1003.3, "last_bar")


def test_screener_answers_when_the_quote_service_fails(monkeypatch):
    def quotes(ids, **kwargs):
        raise RuntimeError("broker down")

    response = _screener_post(monkeypatch, quotes)
    assert response.status_code == 200
    [row] = response.json()["rows"]
    assert (row["prev_close"], row["change_basis"]) == (1003.3, "last_bar")


def test_screener_answers_without_waiting_for_slow_quotes(monkeypatch):
    import time as clock

    from tradex_interfaces.routes import lake_query

    def quotes(ids, **kwargs):
        clock.sleep(0.5)
        quote = {"prev_close": 1000.0, "ts": _epoch_ms(timedelta())}
        return {"quotes": {"NSE:AAA": quote}, "errors": {}}

    monkeypatch.setattr(
        "tradex_interfaces.lake.intraday.OFFICIAL_CHANGE_TIMEOUT_S",
        0.05,
        raising=False,
    )
    response = _screener_post(monkeypatch, quotes)
    assert response.status_code == 200
    [row] = response.json()["rows"]
    assert (row["prev_close"], row["change_basis"]) == (1003.3, "last_bar")
