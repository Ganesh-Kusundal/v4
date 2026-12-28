"""W3D T4: the socket snapshot is read-only.

``_snapshot`` in ``routes/stream.py`` reads the broker's quote, which on a
paper session is the datalake's last close. That value must be delivered on
the socket only — the snapshot must not write it back into broker
state via ``broker.set_quote`` (a read path mutating the broker).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain import BrokerId
from tradex_domain.errors import (
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    RateLimitError,
)
from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price
from tradex_execution.engine import ExecutionEngine, RiskManager
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes.stream import _WsClientSession
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.metrics import MetricsRegistry
from tradex_runtime.session_impl import TradingSession


def test_snapshot_does_not_write_quotes() -> None:
    """Snapshot delivers the datalake close but never calls set_quote."""
    metrics = MetricsRegistry()
    bus = ReactiveBus(metrics=metrics)
    broker = PaperBroker()
    broker.connect()
    # The lake's last close reaches a paper session as the broker's reference
    # price (``price_paper_from_lake`` in serve mode).
    broker.reference_price = lambda inst: (Decimal("250"), datetime(2026, 12, 11, tzinfo=UTC))
    set_quote_calls: list = []
    real_set_quote = broker.set_quote

    def _spy_set_quote(*args, **kwargs):  # noqa: ANN001, ANN202 - spy seam
        set_quote_calls.append((args, kwargs))
        return real_set_quote(*args, **kwargs)

    broker.set_quote = _spy_set_quote  # type: ignore[method-assign]

    engine = ExecutionEngine(
        bus=bus, fill_source=MagicMock(), risk_manager=RiskManager(), metrics=metrics
    )
    session = TradingSession(
        broker=broker,
        bus=bus,
        engine=engine,
        cache=engine.cache,
        broker_id=BrokerId.PAPER,
        metrics=metrics,
    )
    session.start()
    app = create_app(session=session)
    try:
        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws.send_text(json.dumps({
                "type": "subscribe",
                "instruments": ["NSE:RELIANCE"],
                "snapshot": True,
            }))
            ack = ws.receive_json()
            assert ack["type"] == "subscribed"
            frame = ws.receive_json()
    finally:
        session.stop()

    # The snapshot still delivers the datalake-derived quote...
    assert frame["type"] == "quote"
    assert frame["instrument"] == "NSE:RELIANCE"
    assert Decimal(frame["ltp"]) == Decimal("250")
    # ...without writing it into broker state.
    assert set_quote_calls == []


# ---------------------------------------------------------------------------
# One batch call per snapshot
# ---------------------------------------------------------------------------


def _quote(inst):  # noqa: ANN001, ANN202
    return Quote(instrument=inst, ltp=Price(Decimal("100")), timestamp=datetime.now(UTC))


class _BatchBroker:
    """Counts calls; the batch raises ``error`` or leaves out the last ``omit``."""

    def __init__(self, *, error: Exception | None = None, omit: int = 0) -> None:
        self.error, self.omit = error, omit
        self.batch_calls = 0
        self.quote_calls = 0

    def quote_batch(self, instruments):  # noqa: ANN001, ANN202
        self.batch_calls += 1
        assert len(instruments) <= 500
        if self.error is not None:
            raise self.error
        return {i.instrument_id: _quote(i) for i in instruments[: len(instruments) - self.omit]}

    def get_quote(self, inst):  # noqa: ANN001, ANN202
        self.quote_calls += 1
        return _quote(inst)


def _run_snapshot(broker: _BatchBroker, count: int) -> list:
    instruments = [Equity.of("NSE", f"S{n}") for n in range(count)]
    conn = _WsClientSession(None, None, SimpleNamespace(broker=broker), None, 16, None)
    conn.wanted = {i.instrument_id: i for i in instruments}
    conn.depth_mode = {}
    sent: list = []
    conn._send_quote = sent.append

    async def _main() -> None:
        conn.loop = asyncio.get_running_loop()
        await conn._snapshot(instruments)
        await asyncio.sleep(0)  # run the call_soon_threadsafe sends

    asyncio.run(_main())
    return sent


@pytest.mark.parametrize(
    ("prev_close", "expected"),
    [("98", 2.0408), ("0", None), (None, None)],
)
def test_quote_frame_carries_the_change_with_the_price(prev_close, expected) -> None:  # noqa: ANN001
    """A price without its own change ends up next to an older one on screen."""
    inst = Equity.of("NSE", "RELIANCE")
    conn = _WsClientSession(None, None, None, None, 16, None)
    conn.wanted, conn.depth_mode = {inst.instrument_id: inst}, {}
    conn.last_ltp, conn.dropped = {}, [0]
    sent: list = []
    conn._enqueue_tick = lambda frame: sent.append(frame) or 0
    close = Price(Decimal(prev_close)) if prev_close else None
    conn._send_quote(replace(_quote(inst), prev_close=close))
    assert sent[0].get("change_pct") == expected


def test_snapshot_uses_one_batch_call() -> None:
    broker = _BatchBroker()
    sent = _run_snapshot(broker, 60)
    assert (broker.batch_calls, broker.quote_calls) == (1, 0)
    assert len(sent) == 60


def test_snapshot_asks_singly_only_for_what_the_batch_left_out() -> None:
    broker = _BatchBroker(omit=1)
    sent = _run_snapshot(broker, 3)
    assert (broker.batch_calls, broker.quote_calls) == (1, 1)
    assert len(sent) == 3


@pytest.mark.parametrize(
    ("error", "logged"),
    [
        (CapabilityNotSupportedError("secret-token"), 0),
        (ConnectionError("secret-token"), 1),
    ],
)
def test_failed_batch_asks_one_by_one(error: Exception, logged: int, caplog) -> None:
    broker = _BatchBroker(error=error)
    sent = _run_snapshot(broker, 3)
    assert broker.quote_calls == 3
    assert len(sent) == 3
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == logged
    assert all("ConnectionError" in w for w in warnings)
    assert "secret-token" not in caplog.text


@pytest.mark.parametrize("error", [RateLimitError("x"), BudgetExhaustedError("x")])
def test_rate_limited_snapshot_does_not_fan_out(error: Exception) -> None:
    broker = _BatchBroker(error=error)
    sent = _run_snapshot(broker, 3)
    assert broker.quote_calls == 0
    assert sent == []


def test_large_selection_is_cut_into_calls_of_500() -> None:
    broker = _BatchBroker()
    sent = _run_snapshot(broker, 501)
    assert broker.batch_calls == 2
    assert len(sent) == 501


# ---------------------------------------------------------------------------
# W3D T8: datalake root resolved at call time via datalake_root()
# ---------------------------------------------------------------------------


def test_stream_sites_do_not_import_datalake_root_constant() -> None:
    """No stale import-time ``DATALAKE_ROOT`` importer remains in stream files.

    The ``paths`` shim exists only for stale importers; W3D T8 switches
    its three sites to the ``datalake_root()`` resolver so the shim can
    be deleted when the last importer switches.
    """
    from pathlib import Path

    routes = Path(__file__).resolve().parents[1] / "src/tradex_interfaces/routes"
    for name in ("stream.py", "stream_indicators.py"):
        src = (routes / name).read_text()
        assert "DATALAKE_ROOT" not in src, name
        assert "datalake_root()" in src, name


def test_replay_candle_loader_follows_env_set_after_import(monkeypatch, tmp_path) -> None:
    """``_load_replay_candles`` builds its store at the call-time root."""
    from tradex_domain.enums import Timeframe
    from tradex_interfaces.routes.stream import _load_replay_candles
    from tradex_market_data.window_loader import MarketSource
    from tradex_runtime.replay_controller import ReplayStartParams

    captured: dict = {}

    class _CapturingStore:
        def __init__(self, root, metrics=None):  # noqa: ANN001 - fake seam
            captured["root"] = root

    class _EmptyLoader:
        def __init__(self, provider=None):  # noqa: ANN001 - fake seam
            pass

        def load_replay_m1(self, equity, minutes, start_time):  # noqa: ANN001, ANN202
            return SimpleNamespace(source=MarketSource.NONE, candles=())

    monkeypatch.setattr("tradex_market_data.parquet_storage.ParquetStorage", _CapturingStore)
    monkeypatch.setattr(
        "tradex_market_data.market_provider.ParquetMarketProvider",
        lambda store=None, **kwargs: SimpleNamespace(store=store),
    )
    monkeypatch.setattr("tradex_market_data.window_loader.MarketWindowLoader", _EmptyLoader)

    override = tmp_path / "elsewhere-lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(override))
    params = ReplayStartParams(instrument="NSE:RELIANCE", timeframe=Timeframe.M1)
    try:
        _load_replay_candles(params)
    except ValueError:
        pass  # empty fake window — the captured root is the assertion
    assert captured["root"] is not None
    assert str(captured["root"]) == str(override)


def test_indicator_tail_follows_env_set_after_import(monkeypatch, tmp_path) -> None:
    """``_load_datalake_tail`` builds its provider at the call-time root."""
    from tradex_interfaces.routes.stream_indicators import _load_datalake_tail

    captured: dict = {}

    class _CapturingProvider:
        def __init__(self, base_path=None, **kwargs):  # noqa: ANN001 - fake seam
            captured["base_path"] = base_path

    class _EmptyLoader:
        def __init__(self, provider=None):  # noqa: ANN001 - fake seam
            pass

        def history(self, inst, timeframe, start, end):  # noqa: ANN001, ANN202
            return SimpleNamespace(candles=[])

    monkeypatch.setattr(
        "tradex_market_data.market_provider.ParquetMarketProvider", _CapturingProvider
    )
    monkeypatch.setattr("tradex_market_data.window_loader.MarketWindowLoader", _EmptyLoader)

    override = tmp_path / "elsewhere-lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(override))
    result = _load_datalake_tail("NSE:RELIANCE", "1m", 1765416000)
    assert result == []
    assert captured["base_path"] is not None
    assert str(captured["base_path"]) == str(override)
