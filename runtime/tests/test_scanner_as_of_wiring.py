"""Inc2/Inc4 integration: the live snapshot scanner must be anchored.

Inc4py made unanchored snapshot scans empty by design (replay
determinism, X7): with no streamed bar and no explicit ``as_of``, a
``ScannerEngine`` fetches nothing. That is correct for replay/backtest,
but the *live/paper* composition root in ``startup.py`` must opt in
explicitly with the live clock, or every live snapshot scan (no bars
streamed yet) is silently empty.

These tests drive the real ``_scanner_market`` composition root:
live/paper engines fetch a snapshot ending at the injected clock's
``now``; backtest/replay engines stay unanchored and fetch nothing;
the streaming path is unaffected either way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain import (
    OHLC,
    Candle,
    Condition,
    Equity,
    HistoricalSeries,
    Mode,
    Price,
    Quantity,
    ScannerDefinition,
    Timeframe,
)
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.startup import _scanner_market
from tradex_strategy.core.scanner import ScannerEngine

from trading.tests.risk_support import permissive_risk

_INST = Equity.of("NSE", "RELIANCE")
_NOW = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)


def _candle(close: str, ts: datetime) -> Candle:
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.D1,
        ohlc=OHLC(
            open=Price(value=Decimal(close)),
            high=Price(value=Decimal(close)),
            low=Price(value=Decimal(close)),
            close=Price(value=Decimal(close)),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
    )


class _RecordingMarket:
    """Broker-shaped snapshot provider recording its window."""

    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles
        self.calls: list[tuple[datetime, datetime]] = []

    def history(self, instrument, timeframe, start, end) -> HistoricalSeries:
        self.calls.append((start, end))
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=list(self._candles),
            start=start,
            end=end,
        )


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


def _definition() -> ScannerDefinition:
    return ScannerDefinition(
        universe=[_INST],
        conditions=[Condition(name="close", operator=">", threshold=100.0)],
        timeframe=Timeframe.D1,
    )


def _compose_market(mode: Mode, market: _RecordingMarket):
    from tradex_config.schema import AppConfig

    bus = ReactiveBus()
    parts = _scanner_market(
        AppConfig(risk=permissive_risk(), mode=mode),
        broker=market,
        metrics=None,
        wire_strategies=True,
        clock=_FixedClock(_NOW),
    )
    assert parts is not None
    scanner_market, interval, as_of = parts
    engine = ScannerEngine(
        market=scanner_market, min_call_interval=interval, as_of=as_of,
    )
    bus.of_type(Candle).subscribe(on_next=engine.consume)
    return engine, bus


@pytest.mark.parametrize("mode", [Mode.LIVE, Mode.PAPER])
def test_live_snapshot_scans_anchor_to_live_clock(mode: Mode) -> None:
    bars = [_candle("120", _NOW - timedelta(days=i)) for i in range(5)]
    market = _RecordingMarket(bars)
    engine, bus = _compose_market(mode, market)
    try:
        results = engine.run(_definition())
        assert market.calls, "live snapshot scan fetched nothing (unanchored)"
        _, end = market.calls[0]
        assert end == _NOW
        assert len(results) == 1
    finally:
        bus.dispose()


@pytest.mark.parametrize("mode", [Mode.BACKTEST, Mode.REPLAY])
def test_backtest_replay_scans_stay_unanchored(mode: Mode) -> None:
    """Composition-root opt-in only: replay determinism is untouched."""
    market = _RecordingMarket([_candle("120", _NOW)])
    engine, bus = _compose_market(mode, market)
    try:
        assert engine._anchor() is None
        assert engine.run(_definition()) == []
    finally:
        bus.dispose()


def test_live_streaming_path_still_serves_without_provider_call() -> None:
    """Streaming unaffected: a warm buffer needs no snapshot fetch."""
    market = _RecordingMarket([])
    engine, bus = _compose_market(Mode.LIVE, market)
    try:
        for i in range(3):
            engine.consume(_candle("130", _NOW - timedelta(days=2 - i)))
        results = engine.run(_definition())
        assert market.calls == []
        assert len(results) == 1
    finally:
        bus.dispose()
