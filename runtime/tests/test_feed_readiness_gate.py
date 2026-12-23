"""The order gate: FeedReadiness moved and renamed, never deleted (W3B T3, C1/R8)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import tradex_runtime.startup as startup_mod
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import (
    BrokerId,
    CorrelationId,
    Equity,
    OrderRequest,
    OrderSide,
    OrderType,
    Price,
    Quantity,
)
from tradex_domain.events import OrderRejected
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_market_data.feed.readiness import FeedReadiness, FeedState
from tradex_reactive.bus import ReactiveBus

from runtime.tests.test_feed_cold_boot import _fake_live_broker
from runtime.tests.test_live_boot_fail_closed import _live_cfg
from trading.tests.risk_support import permissive_risk

_NOW = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)


def _request(cid: str) -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("1")),
        price=Price(value=Decimal("100")),
        correlation_id=CorrelationId(value=cid),
    )


def _ready() -> FeedReadiness:
    feed = FeedReadiness()
    feed.connected()
    feed.recovery_succeeded(
        last_event_at=_NOW, recovered_through=_NOW, epoch=feed.recovery_started()
    )
    return feed


def _reject_reasons(feed: FeedReadiness, cid: str) -> list[str]:
    bus = ReactiveBus()
    rejected: list[OrderRejected] = []
    bus.of_type(OrderRejected).subscribe(rejected.append)
    engine = ExecutionEngine(
        bus=bus,
        fill_source=SimulatedFillSource(),
        feed_supervisor=feed,
        require_feed=True,
    )
    engine.submit(_request(cid))
    time.sleep(0.05)
    return [r.reason for r in rejected]


def test_stale_feed_blocks_entries() -> None:
    feed = FeedReadiness()
    feed.connected()
    feed.recovery_succeeded(last_event_at=_NOW, recovered_through=_NOW)
    assert feed.ready
    feed.mark_stale()
    assert feed.state is FeedState.DEGRADED
    assert _reject_reasons(feed, "stale") == ["feed_not_ready"]


def test_a_quiet_symbol_refuses_entries_but_not_exits() -> None:
    feed = _ready()
    bus = ReactiveBus()
    rejected: list[OrderRejected] = []
    bus.of_type(OrderRejected).subscribe(rejected.append)
    engine = ExecutionEngine(
        bus=bus,
        fill_source=SimulatedFillSource(clock=lambda: _NOW),
        feed_supervisor=feed,
        require_feed=True,
    )
    reliance = _request("x").instrument

    feed.set_quiet([Equity.of("NSE", "TCS").instrument_id])
    engine.submit(_request("open"))
    assert engine.cache.get_position(reliance).quantity.value == 1

    feed.set_quiet([reliance.instrument_id])
    engine.submit(_request("add"))
    assert [r.reason for r in rejected] == ["feed_not_ready"]
    engine.submit(replace(_request("close"), side=OrderSide.SELL))
    assert len(rejected) == 1
    assert engine.cache.get_position(reliance).quantity.value == 0


def test_ready_only_after_recovery() -> None:
    feed = FeedReadiness()
    assert not feed.ready
    feed.connected()
    assert not feed.ready  # a connected socket proves nothing
    epoch = feed.recovery_started()
    assert not feed.ready
    assert feed.recovery_succeeded(
        last_event_at=_NOW, recovered_through=_NOW, epoch=epoch
    ).ok
    assert feed.ready
    feed.disconnected()  # a reconnect demotes again
    assert not feed.ready


def test_halted_feed_stays_halted() -> None:
    feed = FeedReadiness()
    feed.connected()
    epoch = feed.recovery_started()
    assert not feed.recovery_failed("hole", epoch).ok
    assert feed.state is FeedState.HALTED
    feed.mark_stale()
    feed.disconnected()
    assert feed.state is FeedState.HALTED
    # a verdict from the dead epoch cannot revive it
    late = feed.recovery_succeeded(
        last_event_at=_NOW, recovered_through=_NOW, epoch=epoch
    )
    assert not late.ok
    assert not feed.ready


def test_live_and_paper_boot_bind_readiness_with_require_feed(
    named_tape, monkeypatch, tmp_path
) -> None:
    broker = _fake_live_broker()
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env", lambda _pid, **_kw: broker
    )
    live = startup_mod.boot(_live_cfg(tmp_path))
    paper = startup_mod.boot(
        AppConfig(
            risk=permissive_risk(),
            mode="paper",
            broker_id=BrokerId.PAPER,
            persistence=PersistenceConfig(path=str(tmp_path / "paper.db")),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
    )
    try:
        for session in (live, paper):
            assert isinstance(session.feed_supervisor, FeedReadiness)
            assert session.engine._feed_supervisor is session.feed_supervisor  # noqa: SLF001
            assert session.engine._require_feed is True  # noqa: SLF001
            # READY via recovery, not by default
            assert session.feed_supervisor.ready, (session.mode, session.feed_supervisor.state)
    finally:
        paper.stop()
        live.stop()
