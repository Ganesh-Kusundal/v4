"""W3D T4: the socket snapshot is read-only.

``_snapshot`` in ``routes/stream.py`` fills a missing/paper-placeholder
quote from the datalake's last close. That value must be delivered on
the socket only — the snapshot must not write it back into broker
state via ``broker.set_quote`` (a read path mutating the broker).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain import BrokerId
from tradex_execution.engine import ExecutionEngine, RiskManager
from tradex_interfaces.fastapi_app import create_app
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.metrics import MetricsRegistry
from tradex_runtime.session_impl import TradingSession


class _FakeStore:
    def __init__(self, root, metrics=None):  # noqa: ANN001 - fake seam
        self.root = root

    def date_range(self, symbol):  # noqa: ANN001, ANN202 - fake seam
        now = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
        return (now, now)


class _FakeLoader:
    def __init__(self, provider=None):  # noqa: ANN001 - fake seam
        self.provider = provider

    def history(self, inst, timeframe, start, end):  # noqa: ANN001, ANN202 - fake seam
        candle = SimpleNamespace(
            ohlc=SimpleNamespace(close=SimpleNamespace(value=Decimal("250")))
        )
        return SimpleNamespace(candles=[candle])


def test_snapshot_does_not_write_quotes(monkeypatch) -> None:
    """Snapshot delivers the datalake close but never calls set_quote."""
    monkeypatch.setattr(
        "tradex_market_data.parquet_storage.ParquetStorage", _FakeStore
    )
    monkeypatch.setattr(
        "tradex_market_data.market_provider.ParquetMarketProvider",
        lambda store=None, **kwargs: SimpleNamespace(store=store),
    )
    monkeypatch.setattr(
        "tradex_market_data.window_loader.MarketWindowLoader", _FakeLoader
    )

    metrics = MetricsRegistry()
    bus = ReactiveBus(metrics=metrics)
    broker = PaperBroker()
    broker.connect()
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
        with TestClient(app).websocket_connect("/ws/stream") as ws:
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
