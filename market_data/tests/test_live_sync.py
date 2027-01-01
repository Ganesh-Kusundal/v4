"""Tests for MinuteBarAggregator and LiveMarketSyncer."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import IST
from tradex_market_data.live_sync import LiveMarketSyncer, MinuteBarAggregator, rows_to_frame
from tradex_market_data.sync_service import SyncReport, SyncService, sync_lock


@pytest.fixture(autouse=True)
def _scratch_lake(tmp_path, monkeypatch):
    """Catch-up takes the lake's sync lock: keep it off the real lake."""
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))


def _epoch_ms(day: str, clock: str) -> int:
    return int(
        datetime.fromisoformat(f"{day}T{clock}")
        .replace(tzinfo=IST)
        .timestamp()
        * 1000
    )


def test_minute_bar_aggregator_ohlc_and_delta_volume():
    agg = MinuteBarAggregator()

    # First poll inside 09:20: cumulative day volume = 10,000 (prior minutes)
    rows = agg.ingest(
        {
            "NSE:RELIANCE": {
                "instrument": "NSE:RELIANCE", "broker": "upstox",
                "ts": _epoch_ms("2026-12-16", "09:20:05"),
                "ltp": 2500.0, "volume": 10_000,
            },
            "IDX:NIFTY": {
                "instrument": "IDX:NIFTY", "broker": "upstox",
                "ts": _epoch_ms("2026-12-16", "09:20:05"),
                "ltp": 25900.0, "volume": 0,
            },
        },
        datetime(2026, 12, 16, 9, 20, 5, tzinfo=IST),
    )
    assert rows == []

    # Second & third polls inside 09:20: high/low/close move, cumulative volume rises to 10,350
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:20:25"),
            "ltp": 2504.5, "volume": 10_200,
        }},
        datetime(2026, 12, 16, 9, 20, 25, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:20:50"),
            "ltp": 2498.0, "volume": 10_350,
        }},
        datetime(2026, 12, 16, 9, 20, 50, tzinfo=IST),
    )

    # Minute rolls over to 09:21: emits closed 09:20 bar with delta volume = 350 (NOT 10,350)
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:21:05"),
            "ltp": 2499.5, "volume": 10_420,
        }},
        datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
    )
    assert len(closed) == 1
    bar = closed[0]
    assert bar["symbol"] == "RELIANCE"
    assert bar["kind"] == "equity"
    assert bar["provisional"] is True
    assert bar["source"] == "upstox"
    assert bar["timestamp"] == datetime(2026, 12, 16, 9, 20)
    assert bar["open"] == 2500.0
    assert bar["high"] == 2504.5
    assert bar["low"] == 2498.0
    assert bar["close"] == 2498.0
    assert bar["volume"] is None
    assert bar["quality_flags"] == ("volume_incomplete",)

    # Force flush 09:21: delta volume continues cleanly from 10,350 -> 10,420 = 70
    flushed = agg.flush_due(datetime(2026, 12, 16, 15, 30, 2, tzinfo=IST), force_all=True)
    assert len(flushed) == 1
    assert flushed[0]["timestamp"] == datetime(2026, 12, 16, 9, 21)
    assert flushed[0]["volume"] == 70
    assert flushed[0]["quality_flags"] == ()

    frame = rows_to_frame(closed + flushed)
    assert list(frame.columns) == [
        "symbol", "exchange", "kind", "timeframe", "timestamp",
        "open", "high", "low", "close", "volume", "provisional", "source",
    ]
    assert frame["provisional"].all()
    assert list(frame["source"]) == ["upstox", "upstox"]
    assert len(frame) == 2


def test_live_bar_is_provisional_until_authoritative_history_promotes_it(tmp_path):
    from tradex_market_data.parquet_storage import CONFLICT_REJECT, ParquetStorage

    store = ParquetStorage(tmp_path)
    sampled = rows_to_frame([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 9, 20),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 50, "provisional": True, "source": "upstox",
    }])
    assert store.upsert(sampled, conflict=CONFLICT_REJECT) == 1

    authoritative = pd.DataFrame([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": "2026-12-16 09:20:00",
        "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0,
        "volume": 70,
    }])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 102.0
    assert float(stored.iloc[0]["volume"]) == 70.0
    assert not bool(stored.iloc[0].get("provisional", False))


def test_minute_bar_aggregator_ignores_outside_session_and_handles_missing_symbol():
    agg = MinuteBarAggregator()
    assert (
        agg.ingest(
            {"NSE:INFY": {
                "instrument": "NSE:INFY", "broker": "upstox",
                "ts": _epoch_ms("2026-12-16", "09:14:55"),
                "ltp": 1800.0, "volume": 500,
            }},
            datetime(2026, 12, 16, 9, 14, 55, tzinfo=IST),
        )
        == []
    )
    assert (
        agg.ingest(
            {"NSE:INFY": {
                "instrument": "NSE:INFY", "broker": "upstox",
                "ts": _epoch_ms("2026-12-16", "09:15:10"),
                "ltp": 1805.0, "volume": 600,
            }},
            datetime(2026, 12, 16, 9, 15, 10, tzinfo=IST),
        )
        == []
    )
    # Poll in 09:16 omits INFY -> still finalizes 09:15 INFY bar
    closed = agg.ingest({}, datetime(2026, 12, 16, 9, 16, 0, tzinfo=IST))
    assert len(closed) == 1
    assert closed[0]["symbol"] == "INFY"
    assert closed[0]["timestamp"] == datetime(2026, 12, 16, 9, 15)


def test_live_market_syncer_catchup_and_incremental_flush(monkeypatch):
    converge_calls = []

    def fake_converge(self, instruments, start, end, *, holidays=None):
        converge_calls.append((len(instruments), start, end))
        return SyncReport(
            requested=len(instruments),
            fetched=1,
            written=375,
            converged=True,
            elapsed_s=0.1,
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)

    # Clock returns 09:20:12 after catchup, then one receipt time per poll.
    times = iter(
        [
            datetime(2026, 12, 16, 9, 20, 12, tzinfo=IST),
            datetime(2026, 12, 16, 9, 20, 20, tzinfo=IST),
            datetime(2026, 12, 16, 9, 20, 45, tzinfo=IST),
            datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
            datetime(2026, 12, 16, 9, 21, 25, tzinfo=IST),
            datetime(2026, 12, 16, 9, 22, 5, tzinfo=IST),
        ]
    )
    quote_svc = MagicMock()
    quote_svc.quotes.side_effect = [
        {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", "09:20:20"),
                    "ltp": 2501.0, "volume": 1000,
                }
            },
            "errors": {},
        },
        {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", "09:20:45"),
                    "ltp": 2503.0, "volume": 1150,
                }
            },
            "errors": {},
        },
        {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", "09:21:05"),
                    "ltp": 2504.0, "volume": 1200,
                }
            },
            "errors": {},
        },
        {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", "09:21:25"),
                    "ltp": 2505.0, "volume": 1300,
                }
            },
            "errors": {},
        },
        {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", "09:22:05"),
                    "ltp": 2506.0, "volume": 1400,
                }
            },
            "errors": {},
        },
    ]
    store = MagicMock()
    store.upsert.return_value = 1
    cache_clears = []

    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=quote_svc,
        store=store,
        instruments=[Equity.of("NSE", "RELIANCE")],
        on_bars_written=lambda: cache_clears.append(1),
        clock=lambda: next(times),
    )

    syncer._run_catchup(datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST))
    assert len(converge_calls) == 1
    assert len(cache_clears) == 1
    assert syncer.status()["catchup_cutoff_ist"] == "2026-12-16T09:19:00"

    syncer._poll_once()
    assert store.upsert.call_count == 0

    syncer._poll_once()
    assert store.upsert.call_count == 0

    # 09:20 is the first-ever baseline, so it is incomplete and not written.
    syncer._poll_once()
    assert store.upsert.call_count == 0

    syncer._poll_once()
    assert store.upsert.call_count == 0

    syncer._poll_once()
    assert store.upsert.call_count == 1
    written_df: pd.DataFrame = store.upsert.call_args[0][0]
    assert list(written_df["symbol"]) == ["RELIANCE"]
    assert list(written_df["volume"]) == [150]
    assert syncer.status()["bars_written_total"] == 1
    assert len(cache_clears) == 2

    # Bars at or before catchup_cutoff_ist (09:19) must not be flushed
    syncer._submit_flush(
        [
            {
                "symbol": "RELIANCE",
                "exchange": "NSE",
                "kind": "equity",
                "timeframe": "1m",
                "timestamp": datetime(2026, 12, 16, 9, 19),
                "open": 2499.0,
                "high": 2500.0,
                "low": 2498.0,
                "close": 2499.5,
                "volume": 500,
                "provisional": True,
                "source": "upstox",
            }
        ]
    )
    assert store.upsert.call_count == 1


def test_minute_bar_aggregator_supports_benchmark_symbols():
    from tradex_market_data.paths import BENCHMARK_SYMBOLS

    agg = MinuteBarAggregator(BENCHMARK_SYMBOLS)
    agg.ingest(
        {
            "IDX:NIFTY": {
                "instrument": "IDX:NIFTY", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:10"),
                "ltp": 25750.0, "volume": 999,
            },
            "IDX:INDIA VIX": {
                "instrument": "IDX:INDIA VIX", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:10"),
                "ltp": 14.8, "volume": 0,
            },
            "NSE:GOLDBEES": {
                "instrument": "NSE:GOLDBEES", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:10"),
                "ltp": 103.5, "volume": 5000,
            },
        },
        datetime(2026, 12, 16, 10, 0, 10, tzinfo=IST),
    )
    agg.ingest(
        {
            "IDX:NIFTY": {
                "instrument": "IDX:NIFTY", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:50"),
                "ltp": 25765.0, "volume": 999,
            },
            "IDX:INDIA VIX": {
                "instrument": "IDX:INDIA VIX", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:50"),
                "ltp": 14.9, "volume": 0,
            },
            "NSE:GOLDBEES": {
                "instrument": "NSE:GOLDBEES", "broker": "dhan",
                "ts": _epoch_ms("2026-12-16", "10:00:50"),
                "ltp": 103.7, "volume": 5250,
            },
        },
        datetime(2026, 12, 16, 10, 0, 50, tzinfo=IST),
    )
    closed = agg.ingest({}, datetime(2026, 12, 16, 10, 1, 5, tzinfo=IST))
    by_sym = {row["symbol"]: row for row in closed}
    assert set(by_sym) == {"NIFTY", "INDIAVIX", "GOLDBEES"}
    assert by_sym["NIFTY"]["exchange"] == "IDX"
    assert by_sym["NIFTY"]["kind"] == "index"
    assert by_sym["NIFTY"]["volume"] == 0
    assert by_sym["NIFTY"]["quality_flags"] == ()
    assert by_sym["INDIAVIX"]["close"] == 14.9
    assert by_sym["GOLDBEES"]["exchange"] == "NSE"
    assert by_sym["GOLDBEES"]["kind"] == "equity"
    assert by_sym["GOLDBEES"]["volume"] is None
    assert by_sym["GOLDBEES"]["quality_flags"] == ("volume_incomplete",)


def test_live_market_syncer_runs_benchmark_catchup(monkeypatch):

    import pandas as pd
    from tradex_domain import HistoricalSeries, Timeframe
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity
    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(requested=len(instruments), fetched=1, written=0, converged=True)

    def fake_fetch(self, instruments, timeframe, start, end):
        out = {}
        for inst in instruments:
            out[str(inst.instrument_id)] = HistoricalSeries(
                instrument=inst,
                timeframe=Timeframe.M1,
                start=start,
                end=end,
                candles=[
                    Candle(
                        instrument=inst,
                        timeframe=Timeframe.M1,
                        timestamp=datetime(2026, 12, 16, 9, 15, tzinfo=IST),
                        ohlc=OHLC(
                            open=Price(Decimal("25700")),
                            high=Price(Decimal("25720")),
                            low=Price(Decimal("25690")),
                            close=Price(Decimal("25710")),
                        ),
                        volume=Quantity(Decimal("0")),
                    )
                ],
            )
        return out, {}

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    monkeypatch.setattr(ParallelHistoryFetcher, "fetch", fake_fetch)

    store = MagicMock()
    store.upsert.return_value = 2
    store.read.return_value = pd.DataFrame()
    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=MagicMock(),
        store=store,
        instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(),
        benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY"), "GOLDBEES": ("NSE", "GOLDBEES")},
        clock=lambda: datetime(2026, 12, 16, 9, 20, tzinfo=IST),
    )
    syncer._run_catchup(datetime(2026, 12, 16, 9, 20, tzinfo=IST))
    st = syncer.status()
    assert st["catchup_report"]["benchmarks_written"] == 2
    assert store.upsert.call_count == 1
    assert "IDX:NIFTY" in syncer._instrument_ids
    assert "NSE:GOLDBEES" in syncer._instrument_ids


@pytest.mark.parametrize(
    ("provisional", "closes"),
    [
        (False, [25000.0, 25700.0]),  # a confirmed bar stands
        (True, [25700.0, 25700.0]),  # a live-built bar gives way to the broker's
    ],
)
def test_benchmark_catchup_writes_new_minutes_beside_a_differing_stored_bar(
    tmp_path, monkeypatch, provisional, closes
):
    import pandas as pd
    from tradex_domain import HistoricalSeries, Timeframe
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity
    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher
    from tradex_market_data.parquet_storage import ParquetStorage

    def fake_fetch(self, instruments, timeframe, start, end):
        def series(inst):
            price = Price(Decimal("25700"))
            return HistoricalSeries(
                instrument=inst, timeframe=Timeframe.M1, start=start, end=end,
                candles=[
                    Candle(
                        instrument=inst, timeframe=Timeframe.M1,
                        timestamp=datetime(2026, 12, 16, 9, minute, tzinfo=IST),
                        ohlc=OHLC(open=price, high=price, low=price, close=price),
                        volume=Quantity(Decimal("0")),
                    )
                    for minute in (17, 18)
                ],
            )

        return {str(i.instrument_id): series(i) for i in instruments}, []

    monkeypatch.setattr(ParallelHistoryFetcher, "fetch", fake_fetch)
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([{
        "timestamp": datetime(2026, 12, 16, 9, 17), "symbol": "NIFTY",
        "exchange": "IDX", "timeframe": "1m", "kind": "index",
        "open": 25000.0, "high": 25000.0, "low": 25000.0, "close": 25000.0,
        "volume": 0, "provisional": provisional,
    }]))
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(), benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY")},
    )

    _written, error = syncer._run_benchmark_catchup(
        datetime(2026, 12, 16, 9, 30, tzinfo=IST)
    )

    assert error is None
    stored = store.read(symbols=["NIFTY"]).sort_values("timestamp")
    assert list(stored["close"]) == closes
    assert not stored["provisional"].eq(True).any()


class _RecordingQuotes:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.health_keys = []

    def quotes(self, ids, broker=None, *, pin=False, health_key=None, max_age_seconds=0.0):
        self.calls.append((list(ids), broker, pin))
        self.health_keys.append(health_key)
        return {
            "quotes": {iid: self.payload(iid, broker) for iid in ids},
            "errors": {},
        }


def test_live_poll_uses_its_own_health_key():
    qs = _RecordingQuotes(lambda iid, broker: {"instrument": iid, "broker": broker})
    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=qs,
        store=MagicMock(),
        instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(),
        benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY")},
    )
    syncer._collect_quotes()
    assert len(qs.health_keys) == 2
    assert set(qs.health_keys) == {"live_sync"}


def test_quotes_are_pinned_per_dataset_source():
    current_ts = [_epoch_ms("2026-12-16", "09:20:05")]
    qs = _RecordingQuotes(
        lambda iid, broker: {
            "instrument": iid, "broker": broker,
            "ts": current_ts[0], "ltp": 100.0, "volume": 1000,
        }
    )
    clock_times = [
        datetime(2026, 12, 16, 9, 20, 5, tzinfo=IST),
        datetime(2026, 12, 16, 9, 20, 50, tzinfo=IST),
        datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
        datetime(2026, 12, 16, 9, 21, 50, tzinfo=IST),
        datetime(2026, 12, 16, 9, 22, 5, tzinfo=IST),
    ]
    times = iter(clock_times)
    store = MagicMock()
    store.upsert.return_value = 2
    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=qs,
        store=store,
        instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(),
        benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY")},
        clock=lambda: next(times),
    )
    syncer._poll_once()
    assert sorted((broker, pin) for _, broker, pin in qs.calls) == [
        ("dhan", True), ("upstox", True),
    ]
    ids_by_source = {broker: ids for ids, broker, pin in qs.calls}
    assert ids_by_source["upstox"] == ["NSE:RELIANCE"]
    assert ids_by_source["dhan"] == ["IDX:NIFTY"]

    for when in clock_times[1:]:
        current_ts[0] = int(when.timestamp() * 1000)
        syncer._poll_once()
    assert store.upsert.call_count == 2
    written = store.upsert.call_args_list[-1][0][0]
    assert dict(zip(written["symbol"], written["source"])) == {
        "RELIANCE": "upstox", "NIFTY": "dhan",
    }


def test_provider_handover_starts_new_baseline_without_cross_source_delta():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:20:50"),
            "ltp": 100.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 9, 20, 50, tzinfo=IST),
    )
    first = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "dhan",
            "ts": _epoch_ms("2026-12-16", "09:21:05"),
            "ltp": 101.0, "volume": 5000,
        }},
        datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "dhan",
            "ts": _epoch_ms("2026-12-16", "09:21:50"),
            "ltp": 102.0, "volume": 5500,
        }},
        datetime(2026, 12, 16, 9, 21, 50, tzinfo=IST),
    )
    second = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "dhan",
            "ts": _epoch_ms("2026-12-16", "09:22:05"),
            "ltp": 103.0, "volume": 6000,
        }},
        datetime(2026, 12, 16, 9, 22, 5, tzinfo=IST),
    )
    assert first[0]["source"] == "upstox"
    assert second[0]["source"] == "dhan"
    assert second[0]["volume"] is None
    assert second[0]["quality_flags"] == ("volume_incomplete",)
    assert second[0]["volume"] != 4500


def test_same_minute_provider_mismatch_is_ignored():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:20:05"),
            "ltp": 100.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 9, 20, 5, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "dhan",
            "ts": _epoch_ms("2026-12-16", "09:20:25"),
            "ltp": 999.0, "volume": 5000,
        }},
        datetime(2026, 12, 16, 9, 20, 25, tzinfo=IST),
    )
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:21:05"),
            "ltp": 101.0, "volume": 1100,
        }},
        datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
    )
    assert closed[0]["source"] == "upstox"
    assert closed[0]["close"] == 100.0


def test_previous_day_quote_is_not_relabelled_to_today():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-15", "15:29:00"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg.rejection_counts().get("stale_or_future_timestamp") == 1


def test_delayed_response_using_source_timestamp_buckets_by_receipt_minute():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:59:58"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 9, 59, 55, tzinfo=IST),
    )
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:03"),
            "ltp": 2501.0, "volume": 1100,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert [(row["timestamp"], row["close"]) for row in closed] == [
        (datetime(2026, 12, 16, 9, 59), 2500.0),
    ]
    assert agg._active["RELIANCE"].minute_start == datetime(2026, 12, 16, 10, 0)


def test_quote_without_timestamp_is_rejected():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg.rejection_counts().get("missing_timestamp") == 1


def test_an_index_quote_without_a_trade_time_is_stamped_on_receipt():
    from tradex_market_data.paths import BENCHMARK_SYMBOLS

    agg = MinuteBarAggregator(BENCHMARK_SYMBOLS)
    agg.ingest(
        {"IDX:NIFTY": {"instrument": "IDX:NIFTY", "broker": "dhan", "ts": None, "ltp": 24000.0}},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert agg.rejection_counts() == {}
    assert [bar.minute_start for bar in agg._active.values()] == [datetime(2026, 12, 16, 10, 0)]


def test_poll_once_uses_receipt_time_after_quote_call():
    now = [datetime(2026, 12, 16, 9, 59, 55, tzinfo=IST)]

    class Quotes:
        def quotes(self, ids, broker=None, *, pin=False, health_key=None, max_age_seconds=0.0):
            now[0] = datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST)
            return {
                "quotes": {
                    "NSE:RELIANCE": {
                        "instrument": "NSE:RELIANCE", "broker": "upstox",
                        "ts": _epoch_ms("2026-12-16", "10:00:03"),
                        "ltp": 2500.0, "volume": 1000,
                    }
                },
                "errors": {},
            }

    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=Quotes(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._poll_once()
    assert syncer._aggregator._active["RELIANCE"].minute_start == datetime(
        2026, 12, 16, 10, 0
    )


def test_previous_minute_quote_received_now_is_rejected():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:59:58"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg._active == {}
    assert agg.rejection_counts().get("stale_or_future_timestamp") == 1


def test_missing_volume_is_none_not_zero_in_live_bar():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:05"),
            "ltp": 2500.0, "volume": None,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:01:05"),
            "ltp": 2501.0, "volume": 1200,
        }},
        datetime(2026, 12, 16, 10, 1, 5, tzinfo=IST),
    )
    assert closed[0]["volume"] is None
    assert closed[0]["quality_flags"] == ("volume_incomplete",)


def test_missing_minute_makes_volume_incomplete():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:55"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 55, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:03:05"),
            "ltp": 2501.0, "volume": 1600,
        }},
        datetime(2026, 12, 16, 10, 3, 5, tzinfo=IST),
    )
    bar = agg.flush_due(
        datetime(2026, 12, 16, 10, 3, 10, tzinfo=IST), force_all=True
    )[0]
    assert bar["timestamp"] == datetime(2026, 12, 16, 10, 3)
    assert bar["volume"] is None
    assert bar["quality_flags"] == ("volume_incomplete",)


def test_counter_reset_makes_volume_incomplete():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:05"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:01:05"),
            "ltp": 2501.0, "volume": 500,
        }},
        datetime(2026, 12, 16, 10, 1, 5, tzinfo=IST),
    )
    bar = agg.flush_due(
        datetime(2026, 12, 16, 10, 1, 10, tzinfo=IST), force_all=True
    )[0]
    assert bar["timestamp"] == datetime(2026, 12, 16, 10, 1)
    assert bar["volume"] is None
    assert bar["quality_flags"] == ("volume_incomplete",)


def test_submit_flush_skips_incomplete_volume_bars():
    store = MagicMock()
    store.upsert.return_value = 1
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: datetime(2026, 12, 16, 10, 2, tzinfo=IST),
    )
    base = {
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "provisional": True, "source": "upstox",
    }
    syncer._submit_flush([
        {**base, "timestamp": datetime(2026, 12, 16, 10, 0),
         "volume": None, "quality_flags": ("volume_incomplete",)},
        {**base, "timestamp": datetime(2026, 12, 16, 10, 1), "volume": 50},
    ])
    assert store.upsert.call_count == 1
    written = store.upsert.call_args[0][0]
    assert list(written["volume"]) == [50]
    assert syncer.status()["bars_skipped_incomplete"] == 1


def test_failed_quote_group_is_repaired_from_history(monkeypatch, caplog):
    def quotes(ids, broker=None, **_):
        if broker == "dhan":
            raise RuntimeError("Invalid TOTP")
        return {"quotes": {i: {"broker": broker} for i in ids}, "errors": {}}

    now = [datetime(2026, 12, 16, 12, 56, 10, tzinfo=IST)]
    service = MagicMock()
    service.quotes.side_effect = quotes
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=service,
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(), benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY")},
        clock=lambda: now[0],
    )
    started = []
    monkeypatch.setattr(
        syncer, "_start_catchup", lambda when, symbols=None: started.append(when)
    )

    syncer._schedule_repair(datetime(2026, 12, 16, 12, 55))  # one already waiting
    syncer._poll_once()
    now[0] = datetime(2026, 12, 16, 12, 57, 10, tzinfo=IST)
    syncer._poll_once()
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 13, 3, tzinfo=IST))

    assert started == [datetime(2026, 12, 16, 12, 58)]
    assert caplog.text.count("Invalid TOTP") == 1  # said once, not every poll


def test_skipped_live_bar_is_repaired_from_history(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 18, tzinfo=IST)]
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    started = []
    monkeypatch.setattr(
        syncer, "_start_catchup", lambda when, symbols=None: started.append(when)
    )
    syncer._submit_flush([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 9, 17),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": None, "provisional": True, "source": "upstox",
    }])

    syncer._maybe_retry_catchup(now[0])
    assert started == []  # the venue has not published the minute yet

    now[0] = datetime(2026, 12, 16, 9, 23, 1, tzinfo=IST)
    syncer._maybe_retry_catchup(now[0])
    syncer._maybe_retry_catchup(now[0])
    # ends right after the lost minute: later minutes still belong to the live writer
    assert started == [datetime(2026, 12, 16, 9, 18)]


def test_bar_skipped_while_a_repair_waits_gets_its_own_repair(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 23, tzinfo=IST)]
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    started = []
    monkeypatch.setattr(
        syncer, "_start_catchup", lambda when, symbols=None: started.append(when)
    )

    for minute in (17, 21):
        syncer._submit_flush(
            [{
                "symbol": "RELIANCE", "volume": None,
                "timestamp": datetime(2026, 12, 16, 9, minute),
            }]
        )
    syncer._maybe_retry_catchup(now[0])
    now[0] = datetime(2026, 12, 16, 9, 27, tzinfo=IST)
    syncer._maybe_retry_catchup(now[0])

    assert started == [datetime(2026, 12, 16, 9, 19), datetime(2026, 12, 16, 9, 22)]


def test_catchup_cutoff_uses_verified_end_not_completion_clock(monkeypatch):
    times = iter([
        datetime(2026, 12, 16, 9, 25, 12, tzinfo=IST),
    ])

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(
            requested=len(instruments), fetched=1, written=375, converged=True
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    store = MagicMock()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: next(times),
    )
    syncer._run_catchup(datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST))
    assert syncer.status()["catchup_cutoff_ist"] == "2026-12-16T09:19:00"
    assert syncer.status()["catchup_retry_at"] is None


def test_failed_catchup_schedules_same_day_retry_and_succeeds_later(monkeypatch):
    from datetime import timedelta

    calls = []
    now = [datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)]

    def fake_converge(self, instruments, start, end, *, holidays=None):
        calls.append(end)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return SyncReport(
            requested=len(instruments), fetched=1, written=10, converged=True
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    store = MagicMock()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        catchup_retry_s=30.0, clock=lambda: now[0],
    )
    syncer._run_catchup(now[0])
    st = syncer.status()
    assert st["catchup_cutoff_ist"] is None
    assert st["catchup_retry_at"] == "2026-12-16T09:20:40"
    assert st["catchup_error"] is not None

    syncer._maybe_retry_catchup(now[0] + timedelta(seconds=10))
    assert len(calls) == 1

    now[0] = now[0] + timedelta(seconds=30)
    syncer._maybe_retry_catchup(now[0])
    thread = syncer._catchup_thread
    assert thread is not None
    thread.join(timeout=3)
    assert len(calls) == 2
    st = syncer.status()
    assert st["catchup_cutoff_ist"] == "2026-12-16T09:19:00"
    assert st["catchup_retry_at"] is None
    assert st["catchup_in_progress"] is False


def test_nonconverged_catchup_schedules_retry_without_advancing_cutoff(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)]

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(
            requested=len(instruments), fetched=1, written=10,
            failed={"NSE:RELIANCE": "incomplete"}, converged=False,
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        catchup_retry_s=30.0, clock=lambda: now[0],
    )
    syncer._run_catchup(now[0])
    st = syncer.status()
    assert st["catchup_cutoff_ist"] is None
    assert st["catchup_retry_at"] == "2026-12-16T09:20:40"
    assert st["catchup_error"] is not None
    assert st["catchup_report"]["converged"] is False


def test_live_polling_continues_while_catchup_blocks_and_cutoff_is_verified(monkeypatch):
    import threading

    entered = threading.Event()
    release = threading.Event()

    def fake_converge(self, instruments, start, end, *, holidays=None):
        entered.set()
        assert release.wait(timeout=3)
        return SyncReport(
            requested=len(instruments), fetched=1, written=375, converged=True
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    now = [datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)]

    def quote_response(clock: str, volume: int):
        return {
            "quotes": {
                "NSE:RELIANCE": {
                    "instrument": "NSE:RELIANCE", "broker": "upstox",
                    "ts": _epoch_ms("2026-12-16", clock),
                    "ltp": 2500.0, "volume": volume,
                }
            },
            "errors": {},
        }

    quote_svc = MagicMock()
    quote_svc.quotes.side_effect = [
        quote_response("09:20:20", 1000),
        quote_response("09:21:05", 1200),
        quote_response("09:21:50", 1300),
        quote_response("09:22:05", 1400),
    ]
    store = MagicMock()
    store.upsert.return_value = 1
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=quote_svc,
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._start_catchup(now[0])
    assert entered.wait(timeout=3)
    assert syncer.status()["catchup_in_progress"] is True
    assert syncer.status()["catchup_cutoff_ist"] is None

    for when in (
        datetime(2026, 12, 16, 9, 20, 20, tzinfo=IST),
        datetime(2026, 12, 16, 9, 21, 5, tzinfo=IST),
        datetime(2026, 12, 16, 9, 21, 50, tzinfo=IST),
        datetime(2026, 12, 16, 9, 22, 5, tzinfo=IST),
    ):
        now[0] = when
        syncer._poll_once()

    assert store.upsert.call_count == 1
    live_df = store.upsert.call_args[0][0]
    assert live_df.iloc[0]["timestamp"] == pd.Timestamp("2026-12-16 09:21:00")
    assert list(live_df["volume"]) == [300]
    assert bool(live_df.iloc[0]["provisional"]) is True

    release.set()
    thread = syncer._catchup_thread
    assert thread is not None
    thread.join(timeout=3)
    st = syncer.status()
    assert st["catchup_in_progress"] is False
    assert st["catchup_cutoff_ist"] == "2026-12-16T09:19:00"
    assert st["bars_written_total"] == 1


def test_transient_flush_failure_is_retained_and_retried():
    from datetime import timedelta

    class FlakyStore:
        def __init__(self):
            self.calls = 0
            self.rows = []

        def read(self, **kwargs):
            return pd.DataFrame()

        def upsert(self, df, *, conflict):
            self.calls += 1
            if self.calls == 1:
                raise OSError("disk busy")
            self.rows.append(df)
            return len(df)

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    store = FlakyStore()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._submit_flush([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 10, 0),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 100, "provisional": True, "source": "upstox",
    }])
    assert store.calls == 1
    assert syncer.status()["bars_pending"] == 1
    now[0] = now[0] + timedelta(seconds=6)
    syncer._kick_flush()
    assert store.calls == 2
    assert len(store.rows) == 1
    st = syncer.status()
    assert st["bars_pending"] == 0
    assert st["write_error"] is None


def test_conflict_report_keeps_accepted_rows_and_records_refusal():
    from tradex_market_data.parquet_storage import (
        ConflictingObservationError,
        IngestReport,
    )

    store = MagicMock()
    store.upsert.side_effect = ConflictingObservationError(
        "conflict",
        IngestReport(
            rows_in=2, rows_written=1, conflicts=1, conflict_symbols=("X",)
        ),
    )
    clears = []
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        on_bars_written=lambda: clears.append(1),
        clock=lambda: datetime(2026, 12, 16, 10, 2, tzinfo=IST),
    )
    base = {
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 100, "provisional": True,
        "source": "upstox",
    }
    syncer._submit_flush([
        {**base, "timestamp": datetime(2026, 12, 16, 10, 0)},
        {**base, "timestamp": datetime(2026, 12, 16, 10, 1)},
    ])
    st = syncer.status()
    assert st["bars_written_total"] == 1
    assert st["bars_rejected"] == 1
    assert st["write_error"] is not None
    assert "conflict" in st["write_error"]
    assert st["bars_pending"] == 0
    assert len(clears) == 1


def test_quote_poll_errors_do_not_clear_write_error():
    class BrokenStore:
        def upsert(self, df, *, conflict):
            raise OSError("disk down")

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    quote_svc = MagicMock()
    quote_svc.quotes.return_value = {
        "quotes": {},
        "errors": {
            "NSE:RELIANCE": {
                "code": "upstream_unavailable", "message": "down",
            }
        },
    }
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=quote_svc,
        store=BrokenStore(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._submit_flush([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 10, 0),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 100, "provisional": True, "source": "upstox",
    }])
    assert syncer.status()["write_error"] is not None
    syncer._poll_once()
    st = syncer.status()
    assert st["write_error"] is not None
    assert st["quote_error"] == "quote_errors: 1"
    assert st["last_quote_error_count"] == 1
    assert st["last_error"] == st["write_error"]


def test_partial_quote_errors_keep_valid_quotes_and_report_errors():
    now = [datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST)]
    quote_svc = MagicMock()
    quote_svc.quotes.return_value = {
        "quotes": {
            "NSE:RELIANCE": {
                "instrument": "NSE:RELIANCE", "broker": "upstox",
                "ts": _epoch_ms("2026-12-16", "10:00:05"),
                "ltp": 2500.0, "volume": 1000,
            }
        },
        "errors": {
            "NSE:TCS": {"code": "upstream_unavailable", "message": "down"},
        },
    }
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=quote_svc,
        store=MagicMock(),
        instruments=[Equity.of("NSE", "RELIANCE"), Equity.of("NSE", "TCS")],
        clock=lambda: now[0],
    )
    syncer._poll_once()
    st = syncer.status()
    assert st["last_quote_count"] == 1
    assert st["last_quote_error_count"] == 1
    assert st["quote_error"] == "quote_errors: 1"
    assert "RELIANCE" in syncer._aggregator._active


def test_missing_provider_identity_is_rejected_by_aggregator():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE",
            "ts": _epoch_ms("2026-12-16", "10:00:05"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg._active == {}
    assert agg.rejection_counts().get("missing_provider") == 1


def test_quote_without_provider_identity_is_reported_as_error():
    now = [datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST)]
    quote_svc = MagicMock()
    quote_svc.quotes.return_value = {
        "quotes": {
            "NSE:RELIANCE": {
                "instrument": "NSE:RELIANCE",
                "ts": _epoch_ms("2026-12-16", "10:00:05"),
                "ltp": 2500.0, "volume": 1000,
            }
        },
        "errors": {},
    }
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=quote_svc,
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._poll_once()
    st = syncer.status()
    assert st["last_quote_count"] == 0
    assert st["last_quote_error_count"] == 1
    assert st["quote_error"] == "quote_errors: 1"
    assert syncer._aggregator._active == {}


def test_future_timestamp_within_same_minute_is_rejected():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:55"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg._active == {}
    assert agg.rejection_counts().get("future_timestamp") == 1


def test_missing_mid_bar_volume_does_not_complete_next_bar():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:05"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:50"),
            "ltp": 2501.0, "volume": None,
        }},
        datetime(2026, 12, 16, 10, 0, 50, tzinfo=IST),
    )
    first = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:01:05"),
            "ltp": 2502.0, "volume": 1200,
        }},
        datetime(2026, 12, 16, 10, 1, 5, tzinfo=IST),
    )
    assert first[0]["volume"] is None
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:01:50"),
            "ltp": 2503.0, "volume": 1300,
        }},
        datetime(2026, 12, 16, 10, 1, 50, tzinfo=IST),
    )
    second = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:02:05"),
            "ltp": 2504.0, "volume": 1400,
        }},
        datetime(2026, 12, 16, 10, 2, 5, tzinfo=IST),
    )
    assert second[0]["timestamp"] == datetime(2026, 12, 16, 10, 1)
    assert second[0]["volume"] is None
    assert second[0]["quality_flags"] == ("volume_incomplete",)
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:02:50"),
            "ltp": 2505.0, "volume": 1500,
        }},
        datetime(2026, 12, 16, 10, 2, 50, tzinfo=IST),
    )
    third = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:03:05"),
            "ltp": 2506.0, "volume": 1600,
        }},
        datetime(2026, 12, 16, 10, 3, 5, tzinfo=IST),
    )
    assert third[0]["timestamp"] == datetime(2026, 12, 16, 10, 2)
    assert third[0]["volume"] == 200
    assert third[0]["quality_flags"] == ()


def test_run_loop_retries_catchup_outside_live_session(monkeypatch):
    now = datetime(2026, 12, 16, 16, 0, tzinfo=IST)

    class StopAfterWait:
        def __init__(self):
            self.stopped = False
            self.waits = 0

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.waits += 1
            self.stopped = True
            return True

    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now,
    )
    stop = StopAfterWait()
    syncer._stop_event = stop
    retries = []
    monkeypatch.setattr(syncer, "_start_catchup", lambda when: None)
    monkeypatch.setattr(
        syncer, "_maybe_retry_catchup", lambda when: retries.append(when)
    )
    syncer._run_loop()
    assert retries == [datetime(2026, 12, 16, 16, 0)]
    assert stop.waits == 1


def test_benchmark_catchup_failure_schedules_retry_without_advancing_cutoff(monkeypatch):
    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher

    now = [datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)]

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(
            requested=len(instruments), fetched=1, written=0, converged=True
        )

    def fake_fetch(self, instruments, timeframe, start, end):
        raise RuntimeError("benchmark down")

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    monkeypatch.setattr(ParallelHistoryFetcher, "fetch", fake_fetch)
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        benchmark_broker=MagicMock(), benchmark_broker_name="dhan",
        benchmark_symbols={"NIFTY": ("IDX", "NIFTY")},
        catchup_retry_s=30.0, clock=lambda: now[0],
    )
    syncer._run_catchup(now[0])
    st = syncer.status()
    assert st["catchup_cutoff_ist"] is None
    assert st["catchup_retry_at"] == "2026-12-16T09:20:40"
    assert st["catchup_error"] is not None
    assert "benchmark" in st["catchup_error"]


def test_later_success_does_not_clear_conflict_error():
    from tradex_market_data.parquet_storage import (
        ConflictingObservationError,
        IngestReport,
    )

    store = MagicMock()
    store.upsert.side_effect = [
        ConflictingObservationError(
            "conflict",
            IngestReport(
                rows_in=1, rows_written=0, conflicts=1,
                conflict_symbols=("RELIANCE",),
            ),
        ),
        1,
    ]
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: datetime(2026, 12, 16, 10, 2, tzinfo=IST),
    )
    base = {
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 100, "provisional": True,
        "source": "upstox",
    }
    syncer._submit_flush([
        {**base, "timestamp": datetime(2026, 12, 16, 10, 0)},
    ])
    assert syncer.status()["write_error"] is not None
    syncer._submit_flush([
        {**base, "timestamp": datetime(2026, 12, 16, 10, 1)},
    ])
    st = syncer.status()
    assert st["write_error"] is not None
    assert "conflict" in st["write_error"]
    assert st["last_error"] == st["write_error"]


def test_flush_retries_stop_after_max_attempts():
    from datetime import timedelta

    class AlwaysFailStore:
        def __init__(self):
            self.calls = 0

        def read(self, **kwargs):
            return pd.DataFrame()

        def upsert(self, df, *, conflict):
            self.calls += 1
            raise OSError("down")

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    store = AlwaysFailStore()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._submit_flush([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 10, 0),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 100, "provisional": True, "source": "upstox",
    }])
    assert store.calls == 1
    for delay in (5, 10, 20, 40):
        now[0] = now[0] + timedelta(seconds=delay)
        syncer._kick_flush()
    assert store.calls == 5
    st = syncer.status()
    assert st["bars_pending"] == 0
    assert st["bars_rejected"] == 1
    assert st["write_error"] is not None
    assert "retries exhausted" in st["write_error"]


def test_flush_queue_is_bounded(monkeypatch):
    import tradex_market_data.live_sync as live_sync_module

    class AlwaysFailStore:
        def __init__(self):
            self.calls = 0

        def read(self, **kwargs):
            return pd.DataFrame()

        def upsert(self, df, *, conflict):
            self.calls += 1
            raise OSError("down")

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    store = AlwaysFailStore()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    monkeypatch.setattr(live_sync_module, "_MAX_PENDING_BATCHES", 2)
    base = {
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 100, "provisional": True,
        "source": "upstox",
    }
    for minute in (0, 1, 2):
        syncer._submit_flush([
            {**base, "timestamp": datetime(2026, 12, 16, 10, minute)},
        ])
    st = syncer.status()
    assert store.calls == 1
    assert st["bars_pending"] == 2
    assert st["bars_rejected"] == 1
    assert st["write_error"] is not None
    assert "flush_queue_full" in st["write_error"]


def test_flush_writes_new_bars_beside_one_history_wrote_first(tmp_path):
    import pandas as pd
    from tradex_market_data.parquet_storage import ParquetStorage

    def bar(symbol, price):
        return {
            "timestamp": datetime(2026, 12, 16, 9, 17), "symbol": symbol,
            "exchange": "NSE", "timeframe": "1m", "kind": "equity",
            "open": price, "high": price, "low": price, "close": price,
            "volume": 10,
        }

    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([bar("NIFTY", 25000.0)]))
    syncer = LiveMarketSyncer(
        broker=MagicMock(), quote_service=MagicMock(), store=store,
        instruments=[], broker_name="upstox",
    )
    # Exercise direct ParquetStorage.upsert conflict-rescue fallback (bypassing ohlcv_live).
    syncer._delta_store = None

    assert syncer._write_rows(
        pd.DataFrame([bar("NIFTY", 25700.0), bar("RELIANCE", 1500.0)])
    )

    df = store.read(
        symbols=["NIFTY", "RELIANCE"], start=datetime(2026, 12, 16),
        end=datetime(2026, 12, 17), timeframe="1m",
    )
    assert dict(zip(df["symbol"], df["close"], strict=True)) == {
        "NIFTY": 25000.0, "RELIANCE": 1500.0,
    }
    status = syncer.status()
    assert "conflict" in status["write_error"]
    assert status["bars_written_total"] == 1


def _live_bar(minute, close=100.0):
    return {
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 9, minute),
        "open": close, "high": close, "low": close, "close": close,
        "volume": 100, "provisional": True, "source": "upstox",
    }


def _flush_syncer(store, now):
    return LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )


def _queue_waiting(syncer, *minutes):
    """Queue one batch per minute while a drain is notionally running."""
    syncer._flush_scheduled = True
    for minute in minutes:
        syncer._submit_flush([_live_bar(minute)])
    syncer._flush_scheduled = False


def _written_minutes(df):
    return sorted(ts.strftime("%H:%M") for ts in df["timestamp"])


def _closes(store):
    df = store.read(
        symbols=["RELIANCE"], start=datetime(2026, 12, 16),
        end=datetime(2026, 12, 17), timeframe="1m",
    )
    return {
        ts.strftime("%H:%M"): close
        for ts, close in zip(df["timestamp"], df["close"], strict=True)
    }


def _history_bar(minute, close):
    import pandas as pd

    bar = _live_bar(minute, close)
    del bar["provisional"], bar["source"]
    return pd.DataFrame([bar])


def test_waiting_minutes_are_written_in_one_upsert():
    store = MagicMock()
    store.upsert.side_effect = lambda df, conflict: len(df)
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 10, 0, tzinfo=IST)])
    _queue_waiting(syncer, 20, 21, 22)
    assert syncer.status()["bars_pending"] == 3

    syncer._kick_flush()

    assert store.upsert.call_count == 1
    assert _written_minutes(store.upsert.call_args.args[0]) == ["09:20", "09:21", "09:22"]
    assert syncer.status()["bars_pending"] == 0


def test_bars_history_already_stored_are_dropped_before_the_write(tmp_path):
    from tradex_market_data.parquet_storage import ParquetStorage

    store = ParquetStorage(tmp_path)
    store.upsert(_history_bar(20, 2500.0))
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 10, 0, tzinfo=IST)])

    syncer._submit_flush([_live_bar(20, 2501.0), _live_bar(21, 2502.0)])

    assert _closes(store) == {"09:20": 2500.0, "09:21": 2502.0}
    status = syncer.status()
    assert status["bars_rejected"] == 0
    assert status["bars_pending"] == 0
    assert list((tmp_path / "ingest_quarantine").glob("*")) == []


def test_bars_at_or_before_the_catchup_cutoff_are_not_written():
    store = MagicMock()
    store.upsert.side_effect = lambda df, conflict: len(df)
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 10, 0, tzinfo=IST)])
    _queue_waiting(syncer, 20, 21)
    syncer._catchup_cutoff_ist = datetime(2026, 12, 16, 9, 20)

    syncer._kick_flush()

    assert _written_minutes(store.upsert.call_args.args[0]) == ["09:21"]
    assert syncer.status()["bars_pending"] == 0


@pytest.mark.parametrize("failing", ["upsert", "read"])
def test_failed_merged_flush_keeps_every_bar_for_the_retry(failing):
    from datetime import timedelta

    store = MagicMock()
    store.read.return_value = pd.DataFrame()
    written = []

    def upsert(df, conflict):
        written.append(df)
        return len(df)

    store.upsert.side_effect = upsert
    if failing == "upsert":
        store.upsert.side_effect = [OSError("disk busy"), 3]
    else:
        store.read.side_effect = [OSError("disk busy"), pd.DataFrame()]
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    syncer = _flush_syncer(store, now)
    _queue_waiting(syncer, 20, 21, 22)

    syncer._kick_flush()
    assert syncer.status()["bars_pending"] == 3

    now[0] += timedelta(seconds=6)
    syncer._kick_flush()
    df = store.upsert.call_args.args[0]
    assert _written_minutes(df) == ["09:20", "09:21", "09:22"]
    assert syncer.status()["bars_pending"] == 0


def test_bars_given_up_on_are_scheduled_for_repair():
    from datetime import timedelta

    store = MagicMock()
    store.read.return_value = pd.DataFrame()
    store.upsert.side_effect = OSError("down")
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    syncer = _flush_syncer(store, now)
    _queue_waiting(syncer, 20, 21)

    for _ in range(5):
        syncer._kick_flush()
        now[0] += timedelta(seconds=60)

    assert syncer.status()["bars_rejected"] == 2
    assert syncer._repair_at is not None
    assert syncer._repair_through == datetime(2026, 12, 16, 9, 21)
    assert set(syncer._repair_lost) == {"RELIANCE"}


def test_history_write_racing_a_live_flush_loses_nothing(tmp_path):
    from tradex_market_data.parquet_storage import ParquetStorage

    store = ParquetStorage(tmp_path)
    real_upsert = store.upsert

    def history_first(df, **kwargs):
        store.upsert = real_upsert
        real_upsert(_history_bar(20, 2500.0))
        return real_upsert(df, **kwargs)

    store.upsert = history_first
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 10, 0, tzinfo=IST)])
    # Exercise direct ParquetStorage.upsert race handling (bypassing ohlcv_live).
    syncer._delta_store = None

    syncer._submit_flush([_live_bar(20, 2501.0), _live_bar(21, 2502.0)])

    assert _closes(store) == {"09:20": 2500.0, "09:21": 2502.0}


def test_second_history_write_during_the_rescue_loses_nothing(tmp_path):
    from datetime import timedelta

    from tradex_market_data.parquet_storage import ParquetStorage

    store = ParquetStorage(tmp_path)
    real_upsert = store.upsert
    history = [{**_live_bar(20, 2500.0), "symbol": s} for s in ("A", "B")]

    def history_first(df, **kwargs):
        if history:
            bar = history.pop(0)
            del bar["provisional"], bar["source"]
            real_upsert(pd.DataFrame([bar]))
        return real_upsert(df, **kwargs)

    store.upsert = history_first
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    syncer = _flush_syncer(store, now)
    # Exercise direct ParquetStorage.upsert conflict-rescue race (bypassing ohlcv_live).
    syncer._delta_store = None

    syncer._submit_flush([
        {**_live_bar(minute, 2600.0), "symbol": s} for s in "ABCD" for minute in (20, 21)
    ])
    status = syncer.status()
    assert history == []
    assert (status["bars_pending"], status["bars_rejected"]) == (8, 0)
    assert status["bars_written_total"] == 0

    now[0] += timedelta(seconds=6)
    syncer._kick_flush()

    df = store.read(
        symbols=list("ABCD"), start=datetime(2026, 12, 16),
        end=datetime(2026, 12, 17), timeframe="1m",
    )
    closes = {
        (s, ts.minute): close
        for s, ts, close in zip(df["symbol"], df["timestamp"], df["close"], strict=True)
    }
    expected = {(s, minute): 2600.0 for s in "ABCD" for minute in (20, 21)}
    assert closes == {**expected, ("A", 20): 2500.0, ("B", 20): 2500.0}
    status = syncer.status()
    assert (status["bars_pending"], status["bars_rejected"]) == (0, 0)
    assert status["bars_written_total"] == 6
    assert status["write_error"] is None


def test_batch_queued_during_a_write_is_written_once():
    store = MagicMock()
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 10, 0, tzinfo=IST)])
    written = []

    def upsert(df, conflict):
        if not written:
            syncer._submit_flush([_live_bar(22)])
        written.extend(_written_minutes(df))
        return len(df)

    store.upsert.side_effect = upsert
    _queue_waiting(syncer, 20, 21)
    syncer._kick_flush()

    assert written == ["09:20", "09:21", "09:22"]
    assert syncer.status()["bars_pending"] == 0


def test_repeated_catchup_failures_back_off_and_hold_other_triggers(monkeypatch):
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    converged = [False]

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(
            requested=1, fetched=0, written=0, failed={}, converged=converged[0]
        )

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        catchup_retry_s=30.0, clock=lambda: now[0],
    )

    def pause() -> float:
        syncer._run_catchup(now[0])
        retry_at = datetime.fromisoformat(syncer.status()["catchup_retry_at"])
        return (retry_at - now[0].replace(tzinfo=None)).total_seconds()

    assert [pause() for _ in range(7)] == [30, 60, 120, 240, 480, 480, 480]

    started = []
    monkeypatch.setattr(syncer, "_start_catchup", started.append)
    syncer._schedule_repair(datetime(2026, 12, 16, 9, 50))
    syncer._maybe_retry_catchup(now[0])  # repair is due, the backoff is not
    assert started == []

    converged[0] = True
    syncer._run_catchup(now[0])
    converged[0] = False
    assert pause() == 30


def test_catchup_reports_sync_locked_when_another_sync_runs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(SyncService, "converge", lambda self, *a, **k: calls.append(a))
    now = datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=MagicMock(), instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now,
    )
    with sync_lock(tmp_path):
        syncer._run_catchup(now)
    assert calls == []
    assert syncer.status()["catchup_error"].startswith("sync_locked:")
    assert syncer.status()["catchup_retry_at"] is not None


def _repair_syncer(monkeypatch, now, *symbols, **kwargs):
    """A syncer whose runs are recorded as ``(when, symbols)``, not started."""
    syncer = LiveMarketSyncer(**{
        "broker": MagicMock(), "broker_name": "upstox",
        "quote_service": MagicMock(), "store": MagicMock(),
        "instruments": [Equity.of("NSE", s) for s in symbols or ("RELIANCE",)],
        "clock": lambda: now[0], **kwargs,
    })
    started = []
    monkeypatch.setattr(
        syncer, "_start_catchup",
        lambda when, symbols=None: started.append((when, symbols)),
    )
    return syncer, started


_INDEX_SOURCE = {
    "benchmark_broker_name": "dhan",
    "benchmark_symbols": {"NIFTY": ("IDX", "NIFTY")},
}


def test_large_run_refused_by_the_lock_does_not_delay_the_retry(tmp_path, monkeypatch):
    now = [datetime(2026, 12, 16, 8, 0, tzinfo=IST)]
    syncer, started = _repair_syncer(monkeypatch, now, *(f"S{i}" for i in range(150)))
    syncer._stop_event = _ClockStop(now, [])
    syncer._run_loop()  # the boot run
    with sync_lock(tmp_path):
        syncer._run_catchup(*started[0])

    retry = datetime(2026, 12, 16, 8, 0, 30)
    syncer._maybe_retry_catchup(retry)
    assert started[1:] == [(retry, None)]

    # That run went ahead; a later refused one leaves its spacing in place.
    syncer._catchup_retry_at = datetime(2026, 12, 16, 8, 11)
    now[0] = datetime(2026, 12, 16, 8, 11)
    syncer._maybe_retry_catchup(now[0])
    with sync_lock(tmp_path):
        syncer._run_catchup(*started[2])
    assert syncer._large_run_at == retry


def _fake_converge(monkeypatch, **report):
    calls = []

    def converge(self, instruments, start, end, *, holidays=None):
        calls.append([inst.symbol for inst in instruments])
        return SyncReport(**{
            "requested": len(instruments), "fetched": 0, "written": 0,
            "converged": True, **report,
        })

    monkeypatch.setattr(SyncService, "converge", converge)
    return calls


class _ClockStop:
    """Stop event whose waits move the clock through *times*, then stop the loop."""

    def __init__(self, now, times):
        self._now, self._times, self._stopped = now, iter(times), False

    def is_set(self):
        return self._stopped

    def wait(self, _seconds):
        when = next(self._times, None)
        if when is None:
            self._stopped = True
        else:
            self._now[0] = when


def test_silent_index_source_repairs_no_stocks(monkeypatch):
    def quotes(ids, broker=None, **_):
        if broker == "dhan":
            raise RuntimeError("down")
        return {"quotes": {i: {"broker": broker} for i in ids}, "errors": {}}

    now = [datetime(2026, 12, 16, 12, 57, 10, tzinfo=IST)]
    service = MagicMock()
    service.quotes.side_effect = quotes
    syncer, started = _repair_syncer(
        monkeypatch, now, quote_service=service, **_INDEX_SOURCE
    )
    syncer._poll_once()
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 13, 3, tzinfo=IST))
    assert started == [(datetime(2026, 12, 16, 12, 58), set())]


def test_silent_stock_source_repairs_its_stocks(monkeypatch):
    def quotes(ids, broker=None, **_):
        if broker == "upstox":
            raise RuntimeError("down")
        return {"quotes": {i: {"broker": broker} for i in ids}, "errors": {}}

    now = [datetime(2026, 12, 16, 12, 57, 10, tzinfo=IST)]
    service = MagicMock()
    service.quotes.side_effect = quotes
    syncer, started = _repair_syncer(
        monkeypatch, now, "RELIANCE", "TCS", quote_service=service, **_INDEX_SOURCE
    )
    syncer._poll_once()
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 13, 3, tzinfo=IST))
    assert started == [(datetime(2026, 12, 16, 12, 58), {"RELIANCE", "TCS"})]


def test_benchmark_only_repair_makes_no_stock_history_call(monkeypatch):
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    converge_calls = _fake_converge(monkeypatch)
    syncer, started = _repair_syncer(monkeypatch, now)
    benchmark_calls = []
    results = iter([(0, "benchmark_catchup_failed: down"), (1, None)])
    monkeypatch.setattr(
        syncer, "_run_benchmark_catchup",
        lambda when: benchmark_calls.append(when) or next(results),
    )

    syncer._run_catchup(now[0], symbols=set())
    assert converge_calls == []
    assert len(benchmark_calls) == 1

    # only the benchmarks failed, so only they are retried
    now[0] = datetime(2026, 12, 16, 10, 1, tzinfo=IST)
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] == set()
    syncer._run_catchup(now[0], symbols=set())
    assert syncer.status()["catchup_error"] is None


def test_repair_fetches_only_the_stocks_with_a_lost_bar(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 18, tzinfo=IST)]
    converge_calls = _fake_converge(monkeypatch)
    store = MagicMock()
    store.upsert.side_effect = lambda df, conflict: len(df)
    syncer, started = _repair_syncer(
        monkeypatch, now, "RELIANCE", "TCS", "INFY", store=store
    )
    syncer._submit_flush([
        {**_live_bar(17), "volume": None},
        {**_live_bar(17), "symbol": "TCS"},
        {**_live_bar(17), "symbol": "INFY"},
    ])
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 9, 23, tzinfo=IST))
    assert started[0][1] == {"RELIANCE"}

    syncer._run_catchup(*started[0])
    assert converge_calls == [["RELIANCE"]]


def test_waiting_repairs_add_their_stocks_together(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 23, tzinfo=IST)]
    syncer, started = _repair_syncer(monkeypatch, now)
    lost = datetime(2026, 12, 16, 9, 17)
    syncer._schedule_repair(lost, {"TCS"})
    syncer._schedule_repair(lost, {"INFY"})
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] == {"TCS", "INFY"}

    syncer._schedule_repair(lost, {"SBIN"})  # the finished set is not carried over
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] == {"SBIN"}

    syncer._schedule_repair(lost, {"TCS"})
    syncer._schedule_repair(lost, None)
    syncer._schedule_repair(lost, {"INFY"})
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] is None
    assert len(started) == 3


def test_retry_covers_only_the_stocks_that_failed(monkeypatch):
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    _fake_converge(monkeypatch, converged=False, failed={"TCS": "budget_exhausted"})
    syncer, started = _repair_syncer(monkeypatch, now, "RELIANCE", "TCS", "INFY")
    syncer._run_catchup(now[0])
    now[0] = datetime(2026, 12, 16, 10, 0, 30, tzinfo=IST)
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] == {"TCS"}

    syncer._schedule_repair(datetime(2026, 12, 16, 9, 50), {"INFY"})
    syncer._maybe_retry_catchup(now[0])  # a due repair rides along
    assert started[-1] == (datetime(2026, 12, 16, 10, 0, 30), {"TCS", "INFY"})


def test_run_that_raised_is_retried_for_the_same_stocks(monkeypatch):
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]

    def boom(self, *args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(SyncService, "converge", boom)
    syncer, started = _repair_syncer(monkeypatch, now, "RELIANCE", "TCS")
    syncer._run_catchup(now[0], {"TCS"})
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 10, 1, tzinfo=IST))
    assert started[-1][1] == {"TCS"}


def test_hour_long_outage_stays_inside_the_upstox_window(monkeypatch):
    from datetime import timedelta

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    converge_calls = _fake_converge(monkeypatch, converged=False)
    service = MagicMock()
    service.quotes.side_effect = RuntimeError("down")
    syncer, _ = _repair_syncer(
        monkeypatch, now, *(f"S{i}" for i in range(500)), quote_service=service
    )
    large_runs = []

    def run_now(when, symbols=None):
        syncer._run_catchup(when, symbols)
        if len(converge_calls[-1]) > 100:
            large_runs.append(now[0])

    monkeypatch.setattr(syncer, "_start_catchup", run_now)
    start = now[0]
    syncer._stop_event = _ClockStop(
        now, [start + timedelta(seconds=5 * i) for i in range(1, 721)]
    )
    syncer._run_loop()

    max_large_runs_in_any_30_minutes = max(
        sum(t <= other < t + timedelta(minutes=30) for other in large_runs)
        for t in large_runs
    )
    assert max_large_runs_in_any_30_minutes <= 3
    assert len(large_runs) >= 5  # spaced, not stopped


def test_backoff_still_holds_a_due_full_run(monkeypatch):
    now = [datetime(2026, 12, 17, 9, 15, tzinfo=IST)]
    syncer, started = _repair_syncer(monkeypatch, now)
    syncer._full_run_at = datetime(2026, 12, 16, 15, 36)
    syncer._catchup_retry_at = datetime(2026, 12, 17, 9, 16)
    syncer._maybe_retry_catchup(now[0])
    assert started == []


def test_narrow_run_does_not_move_the_cutoff(monkeypatch):
    now = [datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST)]
    _fake_converge(monkeypatch)
    syncer, _ = _repair_syncer(monkeypatch, now, "RELIANCE", "TCS")
    syncer._run_catchup(now[0])
    before = syncer.status()["catchup_cutoff_ist"]
    assert before == "2026-12-16T09:19:00"
    now[0] = datetime(2026, 12, 16, 9, 40, tzinfo=IST)
    syncer._run_catchup(now[0], {"TCS"})
    assert syncer.status()["catchup_cutoff_ist"] == before


def test_always_failing_stock_does_not_block_the_next_days_full_run(monkeypatch):
    now = [datetime(2026, 12, 16, 15, 40, tzinfo=IST)]
    _fake_converge(monkeypatch, converged=False, failed={"BOSCHLTD": "no_data"})
    syncer, started = _repair_syncer(monkeypatch, now, "RELIANCE", "BOSCHLTD")
    syncer._full_run_at = datetime(2026, 12, 16, 15, 36)
    syncer._run_catchup(now[0], {"BOSCHLTD"})

    syncer._maybe_retry_catchup(datetime(2026, 12, 17, 9, 14, tzinfo=IST))
    assert started[-1][1] == {"BOSCHLTD"}

    syncer._maybe_retry_catchup(datetime(2026, 12, 17, 9, 15, tzinfo=IST))
    assert started[-1][1] is None


def test_one_full_run_after_the_close(monkeypatch):
    now = [datetime(2026, 12, 24, 15, 34, tzinfo=IST)]
    syncer, started = _repair_syncer(monkeypatch, now)
    syncer._aggregator = MagicMock()
    syncer._aggregator.flush_due.return_value = []
    syncer._stop_event = _ClockStop(now, [
        datetime(2026, 12, 24, 15, 35, tzinfo=IST),
        datetime(2026, 12, 24, 15, 36, tzinfo=IST),
        datetime(2026, 12, 24, 15, 40, tzinfo=IST),
        datetime(2026, 12, 25, 15, 40, tzinfo=IST),  # holiday
    ])
    syncer._run_loop()
    boot, *later = started
    assert boot == (datetime(2026, 12, 24, 15, 34), None)
    full_runs = sum(symbols is None for _, symbols in later)
    assert full_runs == 1
    assert later == [(datetime(2026, 12, 24, 15, 36), None)]
    syncer._aggregator.reset.assert_not_called()  # same day


@pytest.mark.parametrize("retrying", [False, True])
@pytest.mark.parametrize("every_stock", [False, True])
def test_second_repair_keeps_only_the_stock_still_losing_bars(
    monkeypatch, every_stock, retrying
):
    stocks = {f"S{i}" for i in range(150)}
    now = [datetime(2026, 12, 16, 9, 21, tzinfo=IST)]
    syncer, started = _repair_syncer(monkeypatch, now, *sorted(stocks))
    first = None if every_stock else stocks
    syncer._schedule_repair(datetime(2026, 12, 16, 9, 16), first)
    syncer._schedule_repair(datetime(2026, 12, 16, 9, 20), {"S0"})
    if retrying:
        syncer._catchup_retry_at = datetime(2026, 12, 16, 9, 21)
    syncer._maybe_retry_catchup(now[0])
    assert started[-1][1] == first

    syncer._catchup_retry_at = None
    syncer._maybe_retry_catchup(datetime(2026, 12, 16, 9, 26, tzinfo=IST))
    assert started[1:] == [(datetime(2026, 12, 16, 9, 21), {"S0"})]


def test_delayed_morning_run_does_not_drop_open_bars(monkeypatch):
    from datetime import timedelta

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]

    def quotes(ids, broker=None, **_):
        when = now[0]
        return {"quotes": {i: {
            "instrument": i, "broker": broker, "ltp": 100.0,
            "ts": int(when.timestamp() * 1000),
            "volume": (when.hour * 60 + when.minute) * 100 + when.second,
        } for i in ids}, "errors": {}}

    service = MagicMock()
    service.quotes.side_effect = quotes
    syncer, started = _repair_syncer(monkeypatch, now, quote_service=service)
    syncer._catchup_retry_at = datetime(2026, 12, 17, 9, 20, 30)
    resets = []
    real_reset = syncer._aggregator.reset
    monkeypatch.setattr(
        syncer._aggregator, "reset", lambda: (resets.append(now[0]), real_reset())
    )
    rows = []
    monkeypatch.setattr(syncer, "_submit_flush", rows.extend)
    open_ = datetime(2026, 12, 17, 9, 15, tzinfo=IST)
    syncer._stop_event = _ClockStop(
        now, [open_ + timedelta(seconds=30 * i) for i in range(13)]
    )
    syncer._run_loop()

    assert started[1] == (datetime(2026, 12, 17, 9, 20, 30), None)
    assert resets == [open_]
    assert [r["timestamp"].minute for r in rows] == [15, 16, 17, 18, 19, 20]
    assert all(r["volume"] is not None for r in rows[1:])


def test_close_run_waits_for_the_large_run_spacing(monkeypatch):
    from datetime import timedelta

    def at(minute):
        return datetime(2026, 12, 16, 15, minute)

    now = [at(15)]
    syncer, started = _repair_syncer(monkeypatch, now, *(f"S{i}" for i in range(150)))
    syncer._full_run_at = datetime(2026, 12, 16, 9, 15)
    for minute in (15, 25, 35):
        syncer._schedule_repair(at(minute) - timedelta(minutes=5), None)
        syncer._maybe_retry_catchup(at(minute))
    assert len(started) == 3

    for minute in (36, 44):
        syncer._maybe_retry_catchup(at(minute))
    assert len(started) == 3
    for minute in (45, 46, 56):
        syncer._maybe_retry_catchup(at(minute))
    assert started[3:] == [(at(45), None)]


def test_stop_respects_shared_deadline_and_skips_kick_flush_on_expiry(monkeypatch):
    import threading
    import time

    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=MagicMock(),
        store=MagicMock(),
        instruments=[Equity.of("NSE", "RELIANCE")],
    )
    release = threading.Event()
    slow_thread = threading.Thread(target=release.wait, daemon=True)
    slow_catchup = threading.Thread(target=release.wait, daemon=True)
    slow_thread.start()
    slow_catchup.start()
    fake_future = MagicMock()
    fake_future.result.side_effect = TimeoutError("flush timed out")
    fake_executor = MagicMock()
    kick_called = []

    syncer._thread = slow_thread
    syncer._catchup_thread = slow_catchup
    syncer._flush_executor = fake_executor
    syncer._flush_futures = [fake_future]
    monkeypatch.setattr(syncer, "_kick_flush", lambda: kick_called.append(True))

    try:
        start = time.monotonic()
        syncer.stop(timeout_s=0.15)
        elapsed = time.monotonic() - start
    finally:
        release.set()
        slow_thread.join(timeout=1.0)
        slow_catchup.join(timeout=1.0)

    # Shared deadline: cumulative wait must be close to timeout_s (well under 2 * timeout_s)
    assert elapsed < 0.25
    fake_executor.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
    assert kick_called == []
    assert syncer._flush_executor is None
    assert syncer.status()["state"] == "stopped"


def test_live_flush_writes_to_live_delta_without_touching_monthly_parquet(tmp_path):
    from tradex_market_data.live_delta import LiveDeltaStore
    from tradex_market_data.parquet_storage import ParquetStorage

    store = ParquetStorage(tmp_path)
    store.upsert(_history_bar(19, 2499.0))
    cold_path = (
        tmp_path
        / "ohlcv"
        / "symbol=RELIANCE"
        / "year=2026"
        / "month=12"
        / "data.parquet"
    )
    cold_mtime = cold_path.stat().st_mtime_ns
    clears = []

    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=MagicMock(),
        store=store,
        instruments=[Equity.of("NSE", "RELIANCE")],
        on_bars_written=lambda: clears.append(1),
        clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=IST),
    )

    syncer._submit_flush([_live_bar(20, 2505.0)])

    assert cold_path.stat().st_mtime_ns == cold_mtime
    delta = LiveDeltaStore(tmp_path)
    assert delta.delta_files() == [
        tmp_path / "ohlcv_live" / "date=2026-12-16" / "minute=0920.parquet"
    ]
    assert clears == [1]
    assert syncer.status()["bars_written_total"] == 1
    assert _closes(store) == {"09:19": 2499.0, "09:20": 2505.0}


def test_startup_catchup_and_close_run_compact_deltas(tmp_path, monkeypatch):
    from datetime import date

    from tradex_market_data.live_delta import LiveDeltaStore
    from tradex_market_data.parquet_storage import ParquetStorage

    _fake_converge(monkeypatch)
    store = ParquetStorage(tmp_path)
    delta = LiveDeltaStore(tmp_path)
    # One prior uncompacted day (2026-12-15) and one today bar (2026-12-16).
    delta.append_minute(
        pd.DataFrame(
            [
                {**_live_bar(20, 2400.0), "timestamp": datetime(2026, 12, 15, 9, 20)},
                _live_bar(21, 2500.0),
            ]
        )
    )
    assert delta.uncompacted_days() == [date(2026, 12, 15), date(2026, 12, 16)]

    syncer = LiveMarketSyncer(
        broker=MagicMock(),
        broker_name="upstox",
        quote_service=MagicMock(),
        store=store,
        instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: datetime(2026, 12, 16, 9, 25, tzinfo=IST),
    )
    syncer._run_catchup(datetime(2026, 12, 16, 9, 25, tzinfo=IST))
    # Morning startup compacts prior day only; today remains in ohlcv_live.
    assert delta.uncompacted_days() == [date(2026, 12, 16)]

    # Close run (15:36) compacts today into cold monthly parquet.
    syncer._run_catchup(datetime(2026, 12, 16, 15, 36, tzinfo=IST))
    assert delta.uncompacted_days() == []
    assert not (tmp_path / "ohlcv_live" / "date=2026-12-16").exists()
    cold_df = store._read_cold(
        symbols=["RELIANCE"],
        start=datetime(2026, 12, 15),
        end=datetime(2026, 12, 17),
    )
    assert list(cold_df["close"]) == [2400.0, 2500.0]


def test_stop_compacts_deltas_only_when_deadline_remains(tmp_path):
    from datetime import date
    import threading

    from tradex_market_data.live_delta import LiveDeltaStore
    from tradex_market_data.parquet_storage import ParquetStorage

    store = ParquetStorage(tmp_path)
    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(pd.DataFrame([_live_bar(22, 2550.0)]))

    # Case 1: deadline expires waiting on thread -> compaction MUST be skipped.
    syncer = _flush_syncer(store, [datetime(2026, 12, 16, 15, 40, tzinfo=IST)])
    release = threading.Event()
    slow_thread = threading.Thread(target=release.wait, daemon=True)
    slow_thread.start()
    syncer._thread = slow_thread
    try:
        syncer.stop(timeout_s=0.05)
    finally:
        release.set()
        slow_thread.join(timeout=1.0)
    assert delta.uncompacted_days() == [date(2026, 12, 16)]

    # Case 2: plenty of deadline -> compaction runs cleanly.
    syncer2 = _flush_syncer(store, [datetime(2026, 12, 16, 15, 40, tzinfo=IST)])
    syncer2.stop(timeout_s=5.0)
    assert delta.uncompacted_days() == []
    cold_df = store._read_cold(
        symbols=["RELIANCE"],
        start=datetime(2026, 12, 16),
        end=datetime(2026, 12, 17),
    )
    assert list(cold_df["close"]) == [2550.0]
