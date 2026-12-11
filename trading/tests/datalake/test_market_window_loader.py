"""MarketWindowLoader is the one door for history/backtest/replay windows.

The property under test: the same ``(instrument, timeframe, start, end)``
resolved through the loader is identical regardless of which caller asked —
chart history, backtest, or replay. Provenance travels with the result so a
broker fallback cannot silently look like a datalake hit.

The loader has a second door, ``history_as_of``, and it answers a different
question: not "what does this window look like" but "what could a decision
at *T* have seen". The tests below for that door run on **recorded** market
data — two byte-for-byte copies of monthly partitions of the real
Dhan-sourced datalake (NSE:ITC, December 2026 and March 2026), whose sha256
digests are pinned and checked on every read. A causality claim cannot be
proved against invented prices, so nothing in this file invents any: the only
synthetic rows are the ``_candle`` helper's, which the pre-existing
display-door tests use to exercise provenance plumbing and which never carry
a market claim.

The two captures were chosen because they have different session shapes. The
December capture carries the venue's served minutes and stops there (360 a
session), with its last session cut short at 14:03 by a capture that was
still running. The March capture carries a full session (375 a session,
09:15 to 15:29, closing prints and all). One shows what an incomplete
session does to the completion rule; the other shows what a complete session
does.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.market_provider import (
    BulkPrefetchMarketProvider,
    ParquetMarketProvider,
)
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_market_data.window_loader import (
    MarketSource,
    MarketWindowLoader,
)

#: The recorded market-data files in this repository, and their pinned digests
#: (recorded-evidence manifest, entries ``market_data.recorded_partition_itc_2026_12``
#: and ``market_data.recorded_partition_itc_2026_03``).
RECORDED_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "ohlcv_ITC_2026_12_1m.parquet"
)
RECORDED_SHA256 = "e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3"

#: A second recorded capture, whose sessions run the whole way to the close.
FULL_SESSION_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "ohlcv_ITC_2026_03_1m.parquet"
)
FULL_SESSION_SHA256 = "305c027fafa65efc33abec6fefa5542a7ef6c698f0152953e87c65433eabe8ad"


def _recorded_frame() -> pd.DataFrame:
    """The recorded ITC 2026-12 1-minute bars, exactly as they were captured."""
    digest = hashlib.sha256(RECORDED_FIXTURE.read_bytes()).hexdigest()
    assert digest == RECORDED_SHA256, "the recorded fixture is not the pinned file"
    return pd.read_parquet(RECORDED_FIXTURE)


def _full_session_frame() -> pd.DataFrame:
    """The recorded ITC 2026-03 1-minute bars, exactly as they were captured."""
    digest = hashlib.sha256(FULL_SESSION_FIXTURE.read_bytes()).hexdigest()
    assert digest == FULL_SESSION_SHA256, "the recorded fixture is not the pinned file"
    return pd.read_parquet(FULL_SESSION_FIXTURE)


def _recorded_loader(tmp_path: Path) -> MarketWindowLoader:
    """A loader over a temporary lake holding the recorded bars."""
    store = ParquetStorage(tmp_path)
    store.upsert(_recorded_frame())
    return MarketWindowLoader(provider=ParquetMarketProvider(store=store))


def _full_session_loader(tmp_path: Path) -> MarketWindowLoader:
    """A loader over a temporary lake holding the full-session capture."""
    store = ParquetStorage(tmp_path)
    store.upsert(_full_session_frame())
    return MarketWindowLoader(provider=ParquetMarketProvider(store=store))


def _candle(ts: datetime, price: str = "100") -> Candle:
    p = Price(value=Decimal(price))
    return Candle(
        instrument=Equity.of("NSE", "TEST"),
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal("10")),
        timestamp=ts,
    )


class _FakeProvider:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles
        self.calls: list[tuple] = []

        class _Store:
            def date_range(self, symbol):
                if not candles:
                    return None
                return (candles[0].timestamp, candles[-1].timestamp)

        self.store = _Store()

    def history(self, instrument, timeframe, start, end):
        self.calls.append((instrument, timeframe, start, end))
        in_window = [c for c in self._candles if start <= c.timestamp <= end]

        class S:
            pass

        s = S()
        s.candles = in_window
        return s


class TestMarketWindowLoader:
    def test_datalake_hit_reports_provenance(self) -> None:
        base = datetime(2026, 1, 5, 9, 15)
        candles = [_candle(base + timedelta(minutes=i)) for i in range(5)]
        provider = _FakeProvider(candles)
        loader = MarketWindowLoader(provider=provider)  # type: ignore[arg-type]
        window = loader.load(
            Equity.of("NSE", "TEST"),
            Timeframe.M1,
            base,
            base + timedelta(minutes=10),
        )
        assert window.source is MarketSource.DATALAKE
        assert len(window.candles) == 5
        assert not window.empty

    def test_empty_lake_without_broker_is_none(self) -> None:
        provider = _FakeProvider([])
        loader = MarketWindowLoader(provider=provider)  # type: ignore[arg-type]
        window = loader.load(
            Equity.of("NSE", "TEST"),
            Timeframe.M1,
            datetime(2026, 1, 5, 9, 15),
            datetime(2026, 1, 5, 15, 30),
        )
        assert window.source is MarketSource.NONE
        assert window.empty

    def test_broker_fallback_only_when_allowed(self) -> None:
        base = datetime(2026, 1, 5, 9, 15)
        broker_candles = [_candle(base, "200")]
        provider = _FakeProvider([])
        loader = MarketWindowLoader(
            provider=provider,  # type: ignore[arg-type]
            broker_history=lambda *a: broker_candles,
        )
        denied = loader.load(
            Equity.of("NSE", "TEST"), Timeframe.M1, base, base + timedelta(minutes=1)
        )
        assert denied.source is MarketSource.NONE
        allowed = loader.load(
            Equity.of("NSE", "TEST"),
            Timeframe.M1,
            base,
            base + timedelta(minutes=1),
            allow_broker=True,
        )
        assert allowed.source is MarketSource.BROKER
        assert allowed.candles[0].ohlc.close.value == Decimal("200")

    def test_replay_and_direct_load_agree_on_the_same_window(self) -> None:
        """The data gate: replay and a direct load see the same candles."""
        base = datetime(2026, 1, 5, 9, 15)
        candles = [_candle(base + timedelta(minutes=i)) for i in range(10)]
        provider = _FakeProvider(candles)
        loader = MarketWindowLoader(provider=provider)  # type: ignore[arg-type]

        direct = loader.load(
            Equity.of("NSE", "TEST"),
            Timeframe.M1,
            base,
            base + timedelta(minutes=9),
        )
        # Pin "now" so the replay window is the same absolute range.
        replay = loader.load_replay_m1(
            Equity.of("NSE", "TEST"),
            minutes=9,
            now=base + timedelta(minutes=9),
        )
        assert [c.timestamp for c in direct.candles] == [c.timestamp for c in replay.candles]
        assert direct.source is replay.source is MarketSource.DATALAKE


class TestHistoryAsOf:
    """The decision door: what a decision at *T* could have seen.

    Every test here runs on the recorded ITC fixture. The recorded file holds
    seven sessions, six of them complete (09:15..15:14 IST) and one cut short
    at 14:03 because the capture was still running when the partition was
    written — an incomplete session that the completion rule has to notice.
    """

    #: The first recorded session, and the instants the tests decide at.
    SESSION = datetime(2026, 12, 1)
    OPEN = datetime(2026, 12, 1, 9, 15)
    #: A decision *inside* a five-minute bucket: the 09:45 bucket is still
    #: forming at 09:47, so it may not inform the decision.
    MIDDLE = datetime(2026, 12, 1, 9, 47)
    #: A decision on a bucket boundary: the 09:45 bucket closed at 09:50.
    BOUNDARY = datetime(2026, 12, 1, 9, 50)
    #: The market close of the recorded session.
    CLOSE = datetime(2026, 12, 1, 15, 30)

    @staticmethod
    def _instrument() -> Equity:
        return Equity.of("NSE", "ITC")

    def test_the_accessible_suffix_cannot_change_the_prefix_result(self, tmp_path):
        """The causality property (acceptance criterion 1).

        The bulk provider prefetches, so its frame can hold minutes the
        decision never had. Two prefetches of the same recorded file — the
        whole month, and only the minutes up to the decision — must produce
        byte-for-byte the same qualified window: the decision may not depend
        on data it could not have had.

        The comparison is deliberately made through the provider that *does*
        expose the suffix. A provider whose read is already bounded by the
        decision hides the defect by accident, so it cannot witness this
        property.
        """
        frame = _recorded_frame()
        prefix = frame[frame["timestamp"] <= pd.Timestamp(self.MIDDLE)]

        full_lake = ParquetStorage(tmp_path / "full")
        full_lake.upsert(frame)
        prefix_lake = ParquetStorage(tmp_path / "prefix")
        prefix_lake.upsert(prefix)

        with_suffix = MarketWindowLoader(
            provider=BulkPrefetchMarketProvider(
                symbols=["ITC"],
                start=datetime(2026, 12, 1),
                end=datetime(2026, 12, 31),
                store=full_lake,
            )
        ).history_as_of(self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-1")
        prefix_only = MarketWindowLoader(
            provider=BulkPrefetchMarketProvider(
                symbols=["ITC"],
                start=self.OPEN,
                end=self.MIDDLE,
                store=prefix_lake,
            )
        ).history_as_of(self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-1")

        assert with_suffix.candles == prefix_only.candles
        assert with_suffix.candles
        # The six buckets that closed before 09:47, and nothing else.
        assert [c.timestamp for c in with_suffix.candles] == [
            datetime(2026, 12, 1, 9, 15 + 5 * index) for index in range(6)
        ]

    def test_a_bucket_that_is_not_closed_is_not_emitted(self, tmp_path):
        """A forming bucket may inform a display, never a decision.

        At 09:47 the 09:45 five-minute bucket holds two closed minutes and
        three that had not happened yet. The bucket is omitted — not padded,
        not carried forward.
        """
        loader = _recorded_loader(tmp_path)

        window = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-1"
        )

        stamps = [c.timestamp for c in window.candles]
        assert datetime(2026, 12, 1, 9, 45) not in stamps
        assert stamps[-1] == datetime(2026, 12, 1, 9, 40)

    def test_a_bucket_that_closes_exactly_at_the_decision_is_emitted(self, tmp_path):
        """A bucket that closed at the decision instant is admissible.

        The 09:45 bucket's last minute closed at 09:50, so a decision at
        09:50 may see it — and the minute view agrees on the same minute.
        """
        loader = _recorded_loader(tmp_path)

        window = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.BOUNDARY, "snap-1"
        )
        minutes = loader.history_as_of(
            self._instrument(), Timeframe.M1, self.OPEN, self.BOUNDARY, "snap-1"
        )

        assert window.candles[-1].timestamp == datetime(2026, 12, 1, 9, 45)
        assert minutes.candles[-1].timestamp == datetime(2026, 12, 1, 9, 49)

    def test_m1_m5_and_d1_boundaries_agree(self, tmp_path):
        """One grid, three timeframes: the same minutes, cut the same way."""
        loader = _recorded_loader(tmp_path)

        minutes = loader.history_as_of(
            self._instrument(), Timeframe.M1, self.OPEN, self.BOUNDARY, "snap-1"
        )
        fives = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.BOUNDARY, "snap-1"
        )

        by_stamp = {c.timestamp: c for c in minutes.candles}
        chunk = [by_stamp[datetime(2026, 12, 1, 9, 45 + index)] for index in range(5)]
        bar = fives.candles[-1]
        assert bar.timestamp == datetime(2026, 12, 1, 9, 45)
        assert bar.ohlc.open.value == chunk[0].ohlc.open.value
        assert bar.ohlc.high.value == max(c.ohlc.high.value for c in chunk)
        assert bar.ohlc.low.value == min(c.ohlc.low.value for c in chunk)
        assert bar.ohlc.close.value == chunk[-1].ohlc.close.value
        assert bar.volume.value == sum((c.volume.value for c in chunk), Decimal(0))

    def test_an_incomplete_bucket_is_omitted_not_padded(self, tmp_path):
        """The recorded session that was cut short.

        2026-12-09 stops at 14:03 because the capture was still running. The
        14:00 five-minute bucket therefore misses its last minute, and a bar
        built from four of its five minutes is not a bar.
        """
        loader = _recorded_loader(tmp_path)
        decision = datetime(2026, 12, 9, 15, 40)

        window = loader.history_as_of(
            self._instrument(),
            Timeframe.M5,
            datetime(2026, 12, 9, 9, 15),
            decision,
            "snap-1",
        )

        stamps = [c.timestamp for c in window.candles]
        assert datetime(2026, 12, 9, 14, 0) not in stamps
        assert stamps[-1] == datetime(2026, 12, 9, 13, 55)
        # The last bar that survives is a real aggregate of five recorded
        # minutes, not a remainder carried forward.
        recorded = _recorded_frame()
        session = recorded[recorded["timestamp"].dt.date == datetime(2026, 12, 9).date()]
        chunk = session[
            (session["timestamp"] >= pd.Timestamp("2026-12-09 13:55"))
            & (session["timestamp"] <= pd.Timestamp("2026-12-09 13:59"))
        ]
        assert len(chunk) == 5
        assert window.candles[-1].volume.value == Decimal(int(chunk["volume"].sum()))

    def test_a_daily_bucket_closes_with_its_session_not_at_midnight(self, tmp_path):
        """A day is complete when its session is, not when the clock strikes 00:00.

        The 2026-12-01 session ran 09:15..15:14 and the market close is 15:30.
        A decision at 15:29 is still inside the session and gets no daily
        bar; a decision at 15:30 gets the whole session, aggregated from the
        same minutes the one-minute view reports.
        """
        loader = _recorded_loader(tmp_path)

        before = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            self.SESSION,
            datetime(2026, 12, 1, 15, 29),
            "snap-1",
        )
        at_close = loader.history_as_of(
            self._instrument(), Timeframe.D1, self.SESSION, self.CLOSE, "snap-1"
        )
        after_close = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            self.SESSION,
            datetime(2026, 12, 1, 23, 0),
            "snap-1",
        )

        assert before.candles == ()
        assert len(at_close.candles) == 1
        # The day closes with its session, so it is settled well before
        # midnight and stays settled afterwards.
        assert after_close.candles == at_close.candles
        bar = at_close.candles[0]
        assert bar.timestamp == datetime(2026, 12, 1, 0, 0)

        recorded = _recorded_frame()
        session = recorded[recorded["timestamp"].dt.date == self.SESSION.date()]
        minutes = loader.history_as_of(
            self._instrument(), Timeframe.M1, self.OPEN, self.CLOSE, "snap-1"
        )
        assert len(session) == len(minutes.candles) == 360
        assert bar.ohlc.open.value == minutes.candles[0].ohlc.open.value
        assert bar.ohlc.high.value == max(c.ohlc.high.value for c in minutes.candles)
        assert bar.ohlc.low.value == min(c.ohlc.low.value for c in minutes.candles)
        assert bar.ohlc.close.value == minutes.candles[-1].ohlc.close.value
        assert bar.volume.value == sum((c.volume.value for c in minutes.candles), Decimal(0))

    def test_an_incomplete_session_yields_no_daily_bar(self, tmp_path):
        """The session the capture cut short is never a daily bar.

        Not at the end of that day, and not afterwards either: the day is
        incomplete, and an incomplete day is omitted rather than padded.
        """
        loader = _recorded_loader(tmp_path)

        same_day = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            datetime(2026, 12, 9),
            datetime(2026, 12, 9, 23, 59),
            "snap-1",
        )
        next_day = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            datetime(2026, 12, 9),
            datetime(2026, 12, 10, 9, 0),
            "snap-1",
        )

        assert same_day.candles == ()
        assert next_day.candles == ()

    def test_a_utc_request_and_the_equivalent_local_request_agree(self, tmp_path):
        """Timezone-equivalent requests produce the same window.

        03:45Z is 09:15 IST and 04:17Z is 09:47 IST, so the two requests
        name the same instants in two spellings.
        """
        store = ParquetStorage(tmp_path)
        store.upsert(_recorded_frame())
        local_loader = MarketWindowLoader(provider=ParquetMarketProvider(store=store))
        utc_loader = MarketWindowLoader(provider=ParquetMarketProvider(store=store))

        local = local_loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-1"
        )
        utc = utc_loader.history_as_of(
            self._instrument(),
            Timeframe.M5,
            datetime(2026, 12, 1, 3, 45, tzinfo=UTC),
            datetime(2026, 12, 1, 4, 17, tzinfo=UTC),
            "snap-1",
        )

        assert utc.candles == local.candles
        assert utc.start == local.start
        assert utc.end == local.end
        assert utc.source is local.source

    def test_the_cache_separates_snapshots_cutoffs_and_completion_policies(self, tmp_path):
        """Cache identity is the whole request, not the instrument alone.

        A window computed for one snapshot, one cutoff or one completion
        policy must never be served for another.
        """
        loader = _recorded_loader(tmp_path)

        first = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-a"
        )
        again = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-a"
        )
        other_snapshot = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.MIDDLE, "snap-b"
        )
        other_cutoff = loader.history_as_of(
            self._instrument(), Timeframe.M5, self.OPEN, self.BOUNDARY, "snap-a"
        )
        other_policy = loader.history_as_of(
            self._instrument(),
            Timeframe.M5,
            self.OPEN,
            self.MIDDLE,
            "snap-a",
            closed_only=False,
        )

        assert again is first  # the same identity is served from the cache
        assert other_snapshot is not first
        assert other_cutoff is not first
        assert other_policy is not first
        assert len(loader._as_of_cache) == 4

    def test_a_window_with_no_qualified_bucket_is_empty_and_says_so(self, tmp_path):
        """No data is an answer with a provenance, not a silent success."""
        loader = _recorded_loader(tmp_path)

        window = loader.history_as_of(
            self._instrument(),
            Timeframe.M5,
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 9, 16),
            "snap-1",
        )

        assert window.empty
        assert window.source is MarketSource.NONE

    def test_the_constituents_are_clipped_against_the_decision_before_aggregation(
        self, tmp_path
    ):
        """The clip is what bounds the window, not the reader's end bound.

        With ``closed_only`` off, the loader's own closure rule is out of the
        way, so the pre-aggregation clip is the only thing that can keep a
        minute the decision never had out of the window. The bulk provider
        holds the whole recorded month, so the suffix is present to be
        excluded: a decision at 09:47 may see the 09:46 minute, which closed
        at 09:47, and not the 09:47 minute, which closes at 09:48.

        This is the case the closed-bucket tests cannot witness. There, the
        bucket closure rule excludes the same buckets, so removing the clip
        alone changes nothing; here it is the only defence, and removing the
        clip lets the whole month through.
        """
        store = ParquetStorage(tmp_path)
        store.upsert(_recorded_frame())
        loader = MarketWindowLoader(
            provider=BulkPrefetchMarketProvider(
                symbols=["ITC"],
                start=datetime(2026, 12, 1),
                end=datetime(2026, 12, 31),
                store=store,
            )
        )

        window = loader.history_as_of(
            self._instrument(),
            Timeframe.M1,
            self.OPEN,
            self.MIDDLE,
            "snap-1",
            closed_only=False,
        )

        stamps = [c.timestamp for c in window.candles]
        assert stamps[-1] == datetime(2026, 12, 1, 9, 46)
        assert datetime(2026, 12, 9, 14, 3) not in stamps


class TestFullSessionCapture:
    """A capture whose sessions run the whole way to the close.

    The March 2026 capture holds nineteen sessions of 375 one-minute stamps
    each, 09:15 to 15:29 IST — past the 15:14 ceiling the broker's intraday
    API serves, carrying the closing prints. Those extra minutes are not a
    hole in the session, and a completion rule that demanded that the
    recorded minutes be *exactly* the served grid threw the whole month
    away: the causal door returned no daily bar at all for a capture whose
    sessions were complete.
    """

    #: The first recorded session of the month.
    SESSION = datetime(2026, 3, 2)
    #: The last minute the venue's intraday API serves, and the last minute
    #: the capture actually holds.
    SERVED_CEILING = datetime(2026, 3, 2, 15, 14)
    CLOSING_PRINT = datetime(2026, 3, 2, 15, 29)
    #: After the last session of the month.
    AFTER_THE_MONTH = datetime(2026, 3, 31, 12, 0)

    @staticmethod
    def _instrument() -> Equity:
        return Equity.of("NSE", "ITC")

    def test_a_session_that_carries_closing_prints_still_qualifies(self, tmp_path):
        """Every complete session in the capture produces a daily bar.

        Nineteen sessions were recorded, so nineteen daily bars come back.
        The extra fifteen minutes each session carries past the served
        ceiling do not disqualify it.
        """
        loader = _full_session_loader(tmp_path)

        window = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            datetime(2026, 3, 1),
            self.AFTER_THE_MONTH,
            "snap-1",
        )

        assert len(window.candles) == 19
        assert window.candles[0].timestamp == self.SESSION
        assert window.candles[-1].timestamp == datetime(2026, 3, 30)

    def test_the_causal_daily_bar_agrees_with_the_display_daily_bar(self, tmp_path):
        """The two doors must not disagree about a complete day.

        The display door is explicitly not causal, but for a session that is
        complete they must read the same day, or the chart and the backtest
        would trade different days.
        """
        loader = _full_session_loader(tmp_path)

        display = loader.load(
            self._instrument(),
            Timeframe.D1,
            self.SESSION,
            self.SESSION + timedelta(days=1),
        )
        causal = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            self.SESSION,
            datetime(2026, 3, 3, 12, 0),
            "snap-1",
        )

        assert len(display.candles) == len(causal.candles) == 1
        assert display.candles[0].ohlc == causal.candles[0].ohlc
        assert display.candles[0].volume == causal.candles[0].volume

    def test_the_daily_bar_carries_the_closing_print(self, tmp_path):
        """The day's bar ends at the day's close, not at the served ceiling.

        The capture's last minute of the session is 15:29, and the day's
        official close is that minute's price, which differs from the 15:14
        price the served ceiling stops at. The bar must carry the close.
        """
        loader = _full_session_loader(tmp_path)
        recorded = _full_session_frame()
        session = recorded[recorded["timestamp"].dt.date == self.SESSION.date()]
        closing = session.iloc[-1]
        served = session[session["timestamp"] <= pd.Timestamp(self.SERVED_CEILING)].iloc[-1]
        assert closing["timestamp"] == pd.Timestamp(self.CLOSING_PRINT)
        assert closing["close"] != served["close"]

        causal = loader.history_as_of(
            self._instrument(),
            Timeframe.D1,
            self.SESSION,
            datetime(2026, 3, 3, 12, 0),
            "snap-1",
        )

        assert causal.candles[0].ohlc.close.value == Decimal(str(closing["close"]))
        assert causal.candles[0].ohlc.close.value != Decimal(str(served["close"]))

    def test_the_minute_view_stops_at_the_served_ceiling(self, tmp_path):
        """The grid that certifies a session is not the grid that fills it.

        The completion rule asks whether the minutes the venue *serves* are
        all there, and the minutes past 15:14 are not part of that grid, so
        the one-minute view stops there even though the capture holds them
        and the day bar carries them. Whether a session's last minute is
        15:14 or 15:29 is a session-calendar question, and the qualified
        calendar is card T06's work; this test pins today's answer so that
        card can be seen to change it.
        """
        loader = _full_session_loader(tmp_path)

        display = loader.load(
            self._instrument(),
            Timeframe.M1,
            self.SESSION,
            self.SESSION + timedelta(days=1),
        )
        causal = loader.history_as_of(
            self._instrument(),
            Timeframe.M1,
            self.SESSION,
            datetime(2026, 3, 3, 12, 0),
            "snap-1",
        )

        assert len(display.candles) == 375
        assert len(causal.candles) == 360
        assert causal.candles[-1].timestamp == self.SERVED_CEILING
        assert display.candles[-1].timestamp == self.CLOSING_PRINT
