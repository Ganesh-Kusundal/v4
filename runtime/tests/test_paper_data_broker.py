"""Paper orders with a separate, read-only data broker (one-API plan, Phase 2)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain import BrokerId, Equity
from tradex_interfaces._helpers import can_bind, feed_status_payload, is_ready, readiness
from tradex_interfaces.fastapi_app import create_app, start_fastapi_server
from tradex_market_data.feed.readiness import FeedState
from tradex_market_data.feed.recovery import HistoryServiceHistoryProvider
from tradex_market_data.graph import FailoverBroker
from tradex_runtime.startup import boot

from trading.tests.risk_support import app_config


def _data_broker(*, quote_error: Exception | None = None, connect_error: Exception | None = None):
    """A stand-in venue: a plain ``PaperBroker`` instance with a stored price,
    counting its lifecycle. Not a subclass - subclassing ``PaperBroker`` swaps
    its data methods for transport pass-throughs."""
    broker = PaperBroker()
    broker.connects = broker.closes = 0
    stamp = datetime(2026, 12, 14, tzinfo=UTC)
    broker.reference_price = lambda inst: (Decimal("1300.5"), stamp)
    real_connect, real_close = broker.connect, broker.close

    def connect() -> None:
        if connect_error is not None:
            raise connect_error
        broker.connects += 1
        real_connect()

    def close() -> None:
        broker.closes += 1
        real_close()

    broker.connect, broker.close = connect, close
    if quote_error is not None:
        def get_quote(instrument):
            raise quote_error

        broker.get_quote = get_quote
    return broker


def _cfg(tmp_path, **changes):
    return app_config(
        broker_id=BrokerId.PAPER, runtime_dir=str(tmp_path),
        **{"mode": "paper", **changes},
    )


def test_data_comes_from_the_data_broker_and_orders_stay_on_paper(tmp_path) -> None:
    data = _data_broker()
    session = boot(_cfg(tmp_path), wire_strategies=False, data_brokers={"dhan": data})
    try:
        assert isinstance(session.broker, PaperBroker) and session.broker is not data
        # Data calls go through the router front, never straight to a broker.
        assert isinstance(session.data_broker, FailoverBroker)
        assert session.market_feed.supervisor is not None
        assert data.connects == 1
        graph = session.market_graph
        assert list(graph.runtimes)[0] == "dhan"
        assert graph.runtimes["dhan"].broker is data
        # Two readiness objects: the feed's, and the order gate's.
        feed_state = session.market_feed.supervisor
        assert feed_state is not session.feed_supervisor
        assert session.feed_supervisor.ready
        # A dead data feed must not close the paper order gate.
        feed_state.disconnected()
        assert feed_state.state is not FeedState.READY
        assert session.feed_supervisor.ready
    finally:
        session.stop()
    assert data.closes >= 1


def test_recovery_reads_no_history_when_no_strategy_runs(tmp_path, monkeypatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        HistoryServiceHistoryProvider, "fetch_bars",
        lambda self, inst, *a: asked.append(str(inst.instrument_id)) or [],
    )
    data = _data_broker()
    data._ws_backend = MagicMock()
    session = boot(_cfg(tmp_path), wire_strategies=False, data_brokers={"dhan": data})
    try:
        session.start_market_feed([Equity.of("NSE", "RELIANCE")])
        assert session.market_feed.supervisor.state is FeedState.READY
        assert asked == []
    finally:
        session.stop()


def test_health_follows_the_data_feed_and_orders_stay_on_paper(tmp_path, monkeypatch) -> None:
    data = _data_broker()
    data._ws_backend = MagicMock()
    session = boot(_cfg(tmp_path), wire_strategies=False, data_brokers={"dhan": data})
    try:
        session.start_market_feed([Equity.of("NSE", "RELIANCE")])
        assert is_ready(session) is True
        assert feed_status_payload(session)["live_orders_enabled"] is True
        session.market_feed.supervisor.disconnected()
        assert is_ready(session) is False
        assert readiness(session).feed_ready is False
        status = feed_status_payload(session)
        assert status["ready"] is False
        assert status["live_orders_enabled"] is True
        assert can_bind(session) is True
        response = TestClient(create_app(session)).get("/health/ready")
        assert response.status_code == 503
        assert response.json()["error"]["message"] == (
            f"feed not ready: {session.market_feed.supervisor.state}"
        )
        serve = MagicMock()
        monkeypatch.setattr("uvicorn.run", serve)
        start_fastapi_server(session)
        serve.assert_called_once()
    finally:
        session.stop()


def test_without_a_data_broker_the_session_broker_is_the_data_source(tmp_path) -> None:
    session = boot(_cfg(tmp_path), wire_strategies=False)
    try:
        assert session.data_broker is session.broker
    finally:
        session.stop()


def test_a_data_broker_is_refused_outside_paper(tmp_path) -> None:
    with pytest.raises(ValueError, match="paper mode only"):
        boot(
            _cfg(tmp_path, mode="backtest"), wire_strategies=False,
            data_brokers={"dhan": _data_broker()},
        )


def test_a_data_call_fails_over_to_the_next_broker_and_benches_the_dead_one(tmp_path) -> None:
    from tradex_domain.errors import BrokerUnavailableError

    down = _data_broker(quote_error=BrokerUnavailableError("venue down"))
    up = _data_broker()
    session = boot(
        _cfg(tmp_path), wire_strategies=False,
        data_brokers={"upstox": down, "dhan": up},
    )
    try:
        graph = session.market_graph
        assert graph.config.primary_quotes == "upstox"  # asked first, and it is down
        quote = session.data_broker.get_quote(Equity.of("NSE", "RELIANCE"))
        assert quote.ltp.value == Decimal("1300.5")  # the venue that is up answered
        assert not graph.runtimes["upstox"].health.available("quotes")
        assert graph.runtimes["dhan"].health.available("quotes")
        assert down.closes == 0
        # The stream runs on the live primary and knows its standby.
        assert session.market_feed.source == "dhan"
    finally:
        session.stop()
    assert down.closes >= 1 and up.closes >= 1


def test_a_data_broker_that_cannot_connect_is_dropped(tmp_path) -> None:
    session = boot(
        _cfg(tmp_path), wire_strategies=False,
        data_brokers={
            "upstox": _data_broker(connect_error=OSError("no route to venue")),
            "dhan": _data_broker(),
        },
    )
    try:
        assert list(session.market_graph.config.brokers) == ["dhan"]
    finally:
        session.stop()
