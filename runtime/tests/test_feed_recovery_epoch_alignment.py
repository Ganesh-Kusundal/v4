"""Task 10 fix round 1: recovered-candle epochs are naive-IST, not UTC.

The sole production history provider (`ParquetHistoryProvider` →
`ParquetMarketProvider` → `candles_from_dataframe` over the parquet store)
returns `Candle`s whose `timestamp` is **tz-naive IST wall time** (the store
strips tz: “storage contract is tz-naive wall time”). The canonical
candle-stamp conversion is `tradex_domain.timeframe.candle_epoch` (naive =
IST), and live aggregator frames carry that same chart epoch. Reading a
naive candle stamp as UTC shifts every recovered epoch by +19800s against
the real recovery instant, the anchors, and live frames — which silently
defeats tail counting, inflates head gaps, and publishes recovered bars at
the wrong chart time.

Every bar in these tests is therefore the production shape: a naive-IST
`Candle`, never a `BarFrame` with a hand-made epoch.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain.enums import Timeframe
from tradex_domain.events import BarRevised
from tradex_domain.instruments import Equity, Instrument
from tradex_domain.market import OHLC, Candle, Quote
from tradex_domain.timeframe import candle_epoch
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.aggregator import BarFrame, SessionBarAggregator
from tradex_market_data.feed.readiness import FeedState, FeedSupervisor
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
from tradex_reactive.bus import ReactiveBus

_RELIANCE = Equity.of("NSE", "RELIANCE")
#: 09:30 IST wall clock, the naive stamp a lake candle carries.
_WALL = datetime(2026, 9, 24, 9, 30)
_EPOCH = candle_epoch(_WALL)  # == 2026-09-24T04:00Z
_EVENT_AT = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
assert _EPOCH == int(_EVENT_AT.timestamp())


def _naive_candle(wall: datetime, *, close: float = 100.5) -> Candle:
    """A lake candle exactly as `candles_from_dataframe` builds one."""
    return Candle(
        instrument=_RELIANCE,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal("100")),
            high=Price(value=Decimal("101")),
            low=Price(value=Decimal("99")),
            close=Price(value=Decimal(str(close))),
        ),
        volume=Quantity(value=Decimal("10")),
        timestamp=wall,  # naive IST wall time — the production shape
    )


class _FakeFeed:
    def __init__(self, instruments: tuple[Instrument, ...]) -> None:
        self.supervisor = FeedSupervisor()
        self._instruments = instruments

    def snapshot_instruments(self) -> tuple[Instrument, ...]:
        return self._instruments


class _Provider:
    def __init__(self, bars: object) -> None:
        self.bars = bars

    def fetch_bars(self, instrument, timeframe, start, end):  # noqa: ANN001
        return self.bars


def _cold_feed() -> _FakeFeed:
    feed = _FakeFeed((_RELIANCE,))
    feed.supervisor.connected()
    feed.supervisor.recovery_started()
    return feed


def _feed_after_disconnect() -> _FakeFeed:
    feed = _cold_feed()
    feed.supervisor.recovery_succeeded(
        last_event_at=_EVENT_AT, recovered_through=_EVENT_AT
    )
    feed.supervisor.disconnected()
    return feed


def _coordinator(feed: _FakeFeed, bars: object, now: datetime) -> FeedRecoveryCoordinator:
    return FeedRecoveryCoordinator(
        feed,
        supervisor=feed.supervisor,
        history_provider=_Provider(bars),
        clock=lambda: now,
    )


# ---------------------------------------------------------------------------
# (a) Cold start: a stale lake candle must not read as READY missing=0
# ---------------------------------------------------------------------------


def test_cold_start_with_a_stale_lake_candle_fails_on_the_tail() -> None:
    feed = _cold_feed()
    coordinator = _coordinator(
        feed,
        [_naive_candle(_WALL)],
        now=_EVENT_AT + timedelta(hours=3),
    )

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "179 missing bars" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED


# ---------------------------------------------------------------------------
# (b) Reconnect: a real-epoch anchor must not inflate the head gap
# ---------------------------------------------------------------------------


def test_reconnect_head_gap_uses_the_candle_epoch_not_naive_as_utc() -> None:
    feed = _feed_after_disconnect()
    coordinator = _coordinator(
        feed,
        [_naive_candle(_WALL + timedelta(minutes=2))],
        now=_EVENT_AT + timedelta(minutes=5),
    )
    # The live-path anchor: a chart-epoch BarFrame at the last event minute.
    coordinator.record_closed_bar(
        BarFrame(
            instrument="NSE:RELIANCE",
            timeframe="1m",
            time=_EPOCH,
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=10.0,
            closed=True,
        )
    )

    outcome = coordinator.recover()

    assert outcome.ok is True
    # Head: one bucket (09:31) between the 09:30 anchor and the replayed
    # 09:32 candle. Tail: two buckets (09:33, 09:34) closed by the 09:35
    # recovery instant that the replay does not contain.
    assert outcome.missing_bars == 3


# ---------------------------------------------------------------------------
# (c) Delivery: naive candle lands at its candle_epoch; no second Candle
# ---------------------------------------------------------------------------


def test_naive_candle_is_delivered_at_its_chart_epoch_and_deduped() -> None:
    bus = ReactiveBus()
    candles: list[Candle] = []
    revisions: list[BarRevised] = []
    bus.of_type(Candle).subscribe(candles.append)
    bus.of_type(BarRevised).subscribe(revisions.append)
    mono = [1000.0]
    aggregator = SessionBarAggregator(
        bus, [_RELIANCE], now=lambda: mono[0]
    )
    feed = _feed_after_disconnect()
    coordinator = _coordinator(
        feed,
        [_naive_candle(_WALL)],
        now=_EVENT_AT + timedelta(minutes=2),
    )
    coordinator.set_on_history(aggregator.ingest_recovered_bars)

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert [candle_epoch(c.timestamp) for c in candles] == [_EPOCH]
    assert int(candles[0].timestamp.timestamp()) == _EPOCH
    per_instrument = aggregator.aggregator_for(_RELIANCE.instrument_id)
    assert per_instrument is not None
    ingested = per_instrument.booked_fill_ledger.original(
        (_RELIANCE.instrument_id, "1m", _EPOCH)
    )
    assert ingested is not None
    assert ingested.last_tick == _WALL, (
        "ingested bucket must start with last_tick at its bar open, not None"
    )

    # A live print inside the same IST minute (09:30:30 IST == 04:00:30Z)
    # revises the recovered bar instead of publishing a second Candle.
    mono[0] = 1005.0
    bus.publish(
        Quote(
            instrument=_RELIANCE,
            ltp=Price(value=Decimal("102")),
            volume=Quantity(value=Decimal("1")),
            timestamp=datetime(2026, 9, 24, 4, 0, 30, tzinfo=UTC),
        )
    )

    assert len(candles) == 1, "same-minute live print published a second Candle"
    assert len(revisions) == 1
    assert revisions[0].frame.time == _EPOCH
    aggregator.dispose()


# ---------------------------------------------------------------------------
# (d) No hook wired (serve shape): the discard is loud, never silent
# ---------------------------------------------------------------------------


def test_recovery_without_a_history_hook_warns_that_bars_are_discarded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    feed = _feed_after_disconnect()
    coordinator = _coordinator(
        feed,
        [_naive_candle(_WALL)],
        now=_EVENT_AT + timedelta(minutes=2),
    )
    assert coordinator._on_history is None  # the serve-shape condition

    with caplog.at_level(logging.WARNING, logger="tradex_market_data.feed.recovery"):
        outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.bars_replayed == 1
    assert feed.supervisor.state is FeedState.READY
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("discarded" in r.getMessage() for r in warnings), (
        "recovered bars were discarded silently — the serve-shape defect"
    )
    # The continuity anchor still advances to the recovered bar: the next
    # recovery resumes after it instead of re-fetching the same window.
    last = coordinator.last_closed_bar("NSE:RELIANCE")
    assert last is not None
    assert candle_epoch(last.timestamp) == _EPOCH
