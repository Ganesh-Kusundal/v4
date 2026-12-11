"""W3B T2 (R8): survivor hub publishes to bus, feeds tape + integrity, drives readiness."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

from tradex_domain import Equity
from tradex_domain.events import FeedGapDetected
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.config import GatewayConfig
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.integrity import FeedIntegrityTracker
from tradex_market_data.feed.readiness import FeedReadiness, FeedState
from tradex_market_data.feed.tape import TapeRecorder
from tradex_reactive.bus import ReactiveBus

INST = Equity.of("NSE", "RELIANCE")
T0 = datetime(2026, 7, 15, 4, 30, tzinfo=UTC)


def _quote(ts: datetime, px: str = "100") -> Quote:
    return Quote(
        instrument=INST,
        ltp=Price(value=Decimal(px)),
        timestamp=ts,
        volume=Quantity(value=Decimal("1")),
    )


def _hub(bus, readiness, recorder, integrity) -> LiveHub:
    hub = LiveHub(
        GatewayConfig(),
        MagicMock(),
        MagicMock(),
        {"dhan": BrokerRuntime("dhan", MagicMock())},
        bus=bus,
        readiness=readiness,
        recorder=recorder,
        integrity=integrity,
    )
    hub._active = "dhan"
    return hub


def test_hub_publishes_quote_to_bus_tape_and_integrity(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TRADEX_RECORD_TAPE", "1")
    bus = ReactiveBus()
    readiness = FeedReadiness()
    tape_path = tmp_path / "tape.jsonl"
    recorder = TapeRecorder(tape_path, broker="dhan")
    integrity = FeedIntegrityTracker()
    hub = _hub(bus, readiness, recorder, integrity)
    quotes: list[Quote] = []
    bus.of_type(Quote).subscribe(quotes.append)

    hub._publish_quote(_quote(T0), "dhan")
    # duplicate tick -> integrity violation surfaces on bus as FeedGapDetected
    gaps: list[FeedGapDetected] = []
    bus.of_type(FeedGapDetected).subscribe(gaps.append)
    hub._publish_quote(_quote(T0), "dhan")

    assert len(quotes) == 2
    assert gaps, "integrity violation must publish FeedGapDetected"
    assert readiness.last_event_at is not None
    recorder.flush()
    assert "RELIANCE" in tape_path.read_text()
    hub.stop()
    recorder.close()


def test_hub_readiness_ready_only_via_recovery_verdict() -> None:
    bus = ReactiveBus()
    readiness = FeedReadiness()
    hub = _hub(bus, readiness, None, None)
    assert not readiness.ready
    hub._publish_quote(_quote(T0), "dhan")
    assert not readiness.ready  # a tick alone never proves continuity
    epoch = readiness.recovery_started()
    result = readiness.recovery_succeeded(
        last_event_at=T0, recovered_through=T0 + timedelta(minutes=1), epoch=epoch
    )
    assert result.ok and readiness.ready and readiness.state is FeedState.READY
    hub.stop()
