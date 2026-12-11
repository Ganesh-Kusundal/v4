"""Tests for ParquetMarketProvider — datalake-backed market provider.

Two kinds of data appear in this file, and they are not interchangeable:

* **Hand written contract cases.** ``_upsert_minute_bars`` writes rows that
  were typed by hand into a temporary store. They are not market data. Every
  test that uses them says so in its own docstring, because a reader must
  never mistake a fixture value for an observation the market made.
* **Recorded market data.** ``trading/tests/fixtures/recorded/ohlcv_ITC_2026_12_1m.parquet``
  is a byte-for-byte copy of one month partition of the real Dhan-sourced
  datalake (NSE:ITC, December 2026, 2449 one-minute bars). Its sha256 is
  pinned below and checked on every read. The causal-window tests use it,
  because a causality claim cannot be proved against invented prices.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import HistoricalSeries
from tradex_domain.research import ObservationCompletion
from tradex_domain.timezones import IST_ZONE
from tradex_market_data.market_provider import (
    BulkPrefetchMarketProvider,
    ParquetMarketProvider,
)
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_market_data.window_loader import MarketWindowLoader

#: The one recorded market-data file in this repository, and its pinned digest
#: (recorded-evidence manifest, entry ``market_data.recorded_partition_itc_2026_12``).
RECORDED_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "ohlcv_ITC_2026_12_1m.parquet"
)
RECORDED_SHA256 = "e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3"

#: The recorded session that is complete in the fixture (09:15..15:14 IST).
RECORDED_SESSION_DAY = datetime(2026, 12, 1)


def _recorded_frame() -> pd.DataFrame:
    """The recorded ITC 2026-12 1-minute bars, exactly as they were captured."""
    digest = hashlib.sha256(RECORDED_FIXTURE.read_bytes()).hexdigest()
    assert digest == RECORDED_SHA256, "the recorded fixture is not the pinned file"
    return pd.read_parquet(RECORDED_FIXTURE)


def _recorded_lake(tmp_path: Path) -> ParquetStorage:
    """A temporary lake holding the recorded bars."""
    store = ParquetStorage(tmp_path)
    store.upsert(_recorded_frame())
    return store


def _upsert_minute_bars(store: ParquetStorage, symbol: str = "RELIANCE") -> None:
    """Write one 1m bar per minute across two days.

    Hand written contract cases, not recorded market data.
    """
    rows = []
    for day in (1, 2):
        for minute in range(9 * 60 + 15, 9 * 60 + 16):
            ts = f"2026-07-{day:02d} 09:{minute % 60:02d}:00"
            rows.append(
                dict(
                    symbol=symbol,
                    exchange="NSE",
                    kind="equity",
                    timeframe="1m",
                    timestamp=ts,
                    open=100,
                    high=102,
                    low=99,
                    close=101,
                    volume=1000,
                )
            )
    store.upsert(pd.DataFrame(rows))


class TestParquetMarketProvider:
    def test_history_preserves_requested_metadata_and_inclusive_bounds(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)
        start = datetime(2026, 7, 1, 9, 15)
        end = datetime(2026, 7, 2, 9, 15)

        series = provider.history(Equity.of("NSE", "RELIANCE"), Timeframe.M1, start, end)

        assert series.instrument.symbol == "RELIANCE"
        assert series.timeframe == Timeframe.M1
        assert series.start == start
        assert series.end == end
        assert [c.timestamp for c in series.candles] == [
            datetime(2026, 7, 1, 9, 15),
            datetime(2026, 7, 2, 9, 15),
        ]

    def test_history_normalizes_timezone_aware_window_without_changing_metadata(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)
        # 03:45Z is 09:15 IST — the same instants as the naive bounds above.
        # (09:15Z would be 14:45 IST and would exclude the Jul 1 09:15 bar.)
        start = datetime(2026, 7, 1, 3, 45, tzinfo=UTC)
        end = datetime(2026, 7, 2, 3, 45, tzinfo=UTC)

        series = provider.history(Equity.of("NSE", "RELIANCE"), Timeframe.M1, start, end)

        assert len(series.candles) == 2
        assert series.start == start
        assert series.end == end

    def test_history_returns_m1_candles(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)

        inst = Equity.of("NSE", "RELIANCE")
        series = provider.history(
            inst,
            Timeframe.M1,
            datetime(2026, 7, 1),
            datetime(2026, 7, 31),
        )
        assert isinstance(series, HistoricalSeries)
        assert len(series.candles) == 2
        assert all(c.timeframe == Timeframe.M1 for c in series.candles)
        assert float(series.candles[0].ohlc.close.value) == 101.0

    def test_history_resamples_to_d1(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)

        inst = Equity.of("NSE", "RELIANCE")
        series = provider.history(
            inst,
            Timeframe.D1,
            datetime(2026, 7, 1),
            datetime(2026, 7, 31),
        )
        assert series.timeframe == Timeframe.D1
        assert len(series.candles) == 2  # one per day

    def test_history_missing_symbol_returns_empty(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)

        inst = Equity.of("NSE", "NONEXISTENT")
        series = provider.history(
            inst,
            Timeframe.D1,
            datetime(2026, 7, 1),
            datetime(2026, 7, 31),
        )
        assert isinstance(series, HistoricalSeries)
        assert series.candles == []

    def test_history_empty_store(self, tmp_path):
        """An empty lake holds no bars at all, so there is nothing to record."""
        store = ParquetStorage(tmp_path)
        provider = ParquetMarketProvider(store=store)
        inst = Equity.of("NSE", "RELIANCE")
        series = provider.history(inst, Timeframe.M1, datetime(2026, 7, 1), datetime(2026, 7, 31))
        assert series.candles == []

    def test_store_property_exposes_underlying_store(self, tmp_path):
        """Hand written contract cases, not recorded market data."""
        store = ParquetStorage(tmp_path)
        _upsert_minute_bars(store)
        provider = ParquetMarketProvider(store=store)
        assert "RELIANCE" in provider.store.symbols()

    def test_default_base_path_constructs(self, tmp_path):
        """Constructing with an explicit base path wires the store (no repo side effects)."""
        provider = ParquetMarketProvider(base_path=str(tmp_path / "nested" / "data"))
        assert provider.store is not None
        # store resolves base_path/ohlcv
        assert (tmp_path / "nested" / "data" / "ohlcv").is_dir()


class TestCausalObservationRead:
    """The decision read: raw constituents, unaggregated.

    Every test in this class runs on the recorded ITC fixture. A causality
    claim cannot be proved against invented prices.
    """

    def test_read_observations_carries_the_declared_closure_policy(self, tmp_path):
        """A stored bar is available when it closed — not before.

        The lake stores closed bars and carries no latency of its own, so the
        availability instant is a declared policy: the 09:15 bar became
        available at 09:16.
        """
        provider = ParquetMarketProvider(store=_recorded_lake(tmp_path))

        observations = provider.read_observations(
            Equity.of("NSE", "ITC"),
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 16),
            snapshot_id="snap-1",
        )

        assert len(observations) == 2
        first = observations[0]
        assert first.interval_start == datetime(2026, 12, 1, 9, 15, tzinfo=IST_ZONE)
        assert first.interval_end == datetime(2026, 12, 1, 9, 16, tzinfo=IST_ZONE)
        assert first.available_at == first.interval_end
        assert first.completion is ObservationCompletion.CLOSED
        assert "snap-1" in first.provenance_ref

    def test_read_observations_hands_over_unaggregated_minutes(self, tmp_path):
        """The read is the raw half of the contract: minutes, not bars.

        The aggregation is the loader's job, and it happens after the clip.
        """
        provider = ParquetMarketProvider(store=_recorded_lake(tmp_path))

        observations = provider.read_observations(
            Equity.of("NSE", "ITC"),
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 20),
            snapshot_id="snap-1",
        )

        assert [o.interval_start for o in observations] == [
            datetime(2026, 12, 1, 9, 15 + minute, tzinfo=IST_ZONE) for minute in range(6)
        ]

    def test_the_bulk_provider_hands_over_the_suffix_it_prefetched(self, tmp_path):
        """The prefetch is the provider's bound; the clip is the loader's job.

        The bulk provider is handed the whole recorded month. Its read keeps
        what it has — including the minutes after the decision — so the
        decision clip is demonstrably the loader's work and not the
        provider's. A provider that pre-clipped would hide the defect this
        read exists to expose.
        """
        bulk = BulkPrefetchMarketProvider(
            symbols=["ITC"],
            start=datetime(2026, 12, 1),
            end=datetime(2026, 12, 10),
            store=_recorded_lake(tmp_path),
        )

        observations = bulk.read_observations(
            Equity.of("NSE", "ITC"),
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 47),
            snapshot_id="snap-1",
        )

        assert observations[-1].interval_start > datetime(2026, 12, 1, 9, 47, tzinfo=IST_ZONE)

    def test_bulk_and_ordinary_providers_agree_on_qualified_windows(self, tmp_path):
        """The two providers must not disagree about a decision's window.

        They read differently on purpose — the ordinary provider reads a
        narrow window from the store, the bulk provider answers from a frame
        that also holds the minutes after the decision — and the qualified
        windows they produce must be the same.
        """
        store = _recorded_lake(tmp_path)
        instrument = Equity.of("NSE", "ITC")
        decision = datetime(2026, 12, 1, 9, 47)

        ordinary = MarketWindowLoader(provider=ParquetMarketProvider(store=store))
        bulk = MarketWindowLoader(
            provider=BulkPrefetchMarketProvider(
                symbols=["ITC"],
                start=datetime(2026, 12, 1),
                end=datetime(2026, 12, 10),
                store=store,
            )
        )

        from_ordinary = ordinary.history_as_of(
            instrument, Timeframe.M5, datetime(2026, 12, 1, 9, 15), decision, "snap-1"
        )
        from_bulk = bulk.history_as_of(
            instrument, Timeframe.M5, datetime(2026, 12, 1, 9, 15), decision, "snap-1"
        )

        assert from_bulk.candles == from_ordinary.candles
        assert from_bulk.source is from_ordinary.source
        assert from_bulk.candles  # the window is not empty, so the check bites

    def test_the_display_path_still_shows_the_forming_bar(self, tmp_path):
        """The display door and the decision door answer different questions.

        ``history`` may show a bar that has not closed — that is what a chart
        wants. The decision door may not: the same 09:47 view has no 09:45
        bar in it, because that bar was still forming.
        """
        store = _recorded_lake(tmp_path)
        provider = ParquetMarketProvider(store=store)
        instrument = Equity.of("NSE", "ITC")

        display = provider.history(
            instrument,
            Timeframe.M5,
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 47),
        )
        decision = MarketWindowLoader(provider=provider).history_as_of(
            instrument,
            Timeframe.M5,
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 47),
            "snap-1",
        )

        assert display.candles[-1].timestamp == datetime(2026, 12, 1, 9, 45)
        assert decision.candles[-1].timestamp == datetime(2026, 12, 1, 9, 40)
