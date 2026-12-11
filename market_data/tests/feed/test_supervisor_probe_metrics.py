"""W3B T7/T8: supervisor-before-first-switch, probe every broker, metrics move."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from gateway_support import FakeBroker, FakeClock, gateway_config, make_quote, equity
from tradex_domain.market import Quote
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.readiness import FeedReadiness, FeedState
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.feed.recovery import HistoryServiceHistoryProvider


def _hub(clock, **kw):
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {"dhan": BrokerRuntime("dhan", dhan), "upstox": BrokerRuntime("upstox", upstox)}
    cfg = gateway_config(stale_after_seconds=15.0, halt_after_seconds=7200.0)
    hub = LiveHub(
        cfg,
        MarketDataRouter(cfg, runtimes, clock=clock),
        InstrumentDirectory(runtimes),
        runtimes,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 10, 11, 0, tzinfo=UTC),
        **kw,
    )
    return hub, dhan, upstox


def test_supervisor_ensured_before_first_switch() -> None:
    clock = FakeClock(1000.0)
    hub, _dhan, _upstox = _hub(clock)
    assert hub._supervisor is None
    hub._switch_to("dhan", reason="initial")
    assert hub._supervisor is not None
    assert hub._supervisor_thread is not None and hub._supervisor_thread.is_alive()
    hub.stop()


def test_metrics_move_under_stalled_feed() -> None:
    clock = FakeClock(1000.0)
    gauges: dict[str, float] = {}

    def on_gauge(name, value):
        gauges[name] = value

    hub, dhan, _upstox = _hub(clock, on_gauge=on_gauge)
    hub._active = "dhan"
    hub._publish_quote(make_quote(equity()), "dhan")
    hub._emit_gauges()
    assert gauges["live_tick_age_seconds"] < 15.0
    clock.advance(42)
    hub._emit_gauges()
    assert gauges["live_tick_age_seconds"] >= 42.0
    hub._halted_since = clock()
    clock.advance(7)
    hub._emit_gauges()
    assert gauges["live_halted_seconds"] >= 7.0
    assert "live_consecutive_failures_dhan" in gauges
    hub.stop()


def test_recovery_verdict_drives_readiness_not_ticks() -> None:
    readiness = FeedReadiness()
    assert not readiness.ready
    epoch = readiness.recovery_started()

    class _Coordinator:
        def recover(self):
            return readiness.recovery_succeeded(
                last_event_at=datetime(2026, 7, 15, 4, 30, tzinfo=UTC),
                recovered_through=datetime(2026, 7, 15, 4, 45, tzinfo=UTC),
                epoch=epoch,
            )

    hub, _d, _u = _hub(FakeClock(1000.0), readiness=readiness, recovery=_Coordinator())
    hub.request_recovery()
    assert readiness.ready and readiness.state is FeedState.READY
    hub.stop()


def test_history_service_provider_returns_series_candles() -> None:
    service = MagicMock()
    candle = MagicMock()
    service.history.return_value = MagicMock(candles=[candle])
    provider = HistoryServiceHistoryProvider(service)
    out = provider.fetch_bars(
        equity(), "1m", datetime(2026, 7, 15, tzinfo=UTC), datetime(2026, 7, 15, 1, tzinfo=UTC)
    )
    assert out == (candle,)
    _, kwargs = service.history.call_args
    assert kwargs["source"] == "datalake"
