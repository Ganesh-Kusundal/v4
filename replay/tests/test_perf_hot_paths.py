"""Backtest hot paths: bisect lookups and the recording-signal cursor.

Characterization half: every lookup below is asserted against a plain-scan
oracle written out in the test — the pre-existing semantics, including the
unsorted-series fallback (``_bar_volume_provider`` already assumed
time-ordered bars; the scan here is the reference for both orders).
Complexity half: probe candles / signals count how often the engine touches
them, which must be O(1)-ish per call after the change, not O(bars).
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_domain import OHLC, Candle, OrderSide, Signal, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import (
    BacktestEngine,
    _bar_volume_provider,
    _candles_timestamp_index,
    adv_provider_from_candles,
)

INST = Equity.of("NSE", "RELIANCE")
TCS = Equity.of("NSE", "TCS")
BASE = datetime(2026, 1, 5, 9, 15, tzinfo=UTC)


def _candle(i: int, close: str = "100", vol: str = "1000", inst=INST) -> Candle:
    p = Price(value=Decimal(close))
    return Candle(
        instrument=inst, timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal(vol)),
        timestamp=BASE + timedelta(minutes=i),
    )


def _pos(qty: str = "10"):
    return SimpleNamespace(
        instrument=INST, quantity=Quantity(value=Decimal(qty))
    )


def _scan_mtm(candles, as_of) -> Decimal:
    if as_of is None:
        last = candles[-1].ohlc.close.value
    else:
        known = [c for c in candles if c.timestamp <= as_of]
        if not known:
            return Decimal("0")
        last = known[-1].ohlc.close.value
    return Decimal("10") * Decimal(str(last))


class TestMarkToMarketBisect:
    @pytest.mark.parametrize(
        "offset", [-1, 0, 1, 250, 499, 500, 501, 10_000]
    )
    def test_indexed_mtm_matches_scan_oracle(self, offset: int) -> None:
        candles = [_candle(i, close=str(100 + i)) for i in range(500)]
        by_id = {INST.instrument_id: candles}
        as_of = BASE + timedelta(minutes=offset)
        engine = BacktestEngine()
        got = engine._mark_to_market(
            {INST.instrument_id: _pos()}, by_id, as_of,
            timestamp_index=_candles_timestamp_index(by_id),
        )
        assert got == _scan_mtm(candles, as_of)

    def test_indexed_mtm_without_timestamp_matches_scan(self) -> None:
        candles = [_candle(i, close=str(100 + i)) for i in range(50)]
        by_id = {INST.instrument_id: candles}
        got = BacktestEngine._mark_to_market(
            {INST.instrument_id: _pos()}, by_id, None,
            timestamp_index=_candles_timestamp_index(by_id),
        )
        assert got == _scan_mtm(candles, None)

    def test_unsorted_series_falls_back_to_scan_semantics(self) -> None:
        # Deliberately out of order: timestamps 0, 2, 1, 3 minutes.
        candles = [_candle(i, close=str(100 + i)) for i in (0, 2, 1, 3)]
        by_id = {INST.instrument_id: candles}
        index = _candles_timestamp_index(by_id)
        assert index[INST.instrument_id] is None  # detected unsorted
        as_of = BASE + timedelta(minutes=1)
        got = BacktestEngine._mark_to_market(
            {INST.instrument_id: _pos()}, by_id, as_of, timestamp_index=index
        )
        # Scan semantics: last (in list order) candle at or before as_of is
        # the minute-1 candle, close 101.
        assert got == _scan_mtm(candles, as_of) == Decimal("1010")

    def test_no_index_argument_keeps_scan_semantics(self) -> None:
        candles = [_candle(i, close=str(100 + i)) for i in (0, 2, 1, 3)]
        by_id = {INST.instrument_id: candles}
        as_of = BASE + timedelta(minutes=1)
        got = BacktestEngine._mark_to_market(
            {INST.instrument_id: _pos()}, by_id, as_of
        )
        assert got == Decimal("1010")


class _ProbeCandle:
    """Duck candle counting timestamp reads."""

    def __init__(self, ts: datetime, vol: int) -> None:
        self._ts = ts
        self.volume = SimpleNamespace(value=Decimal(vol))
        self.timestamp_reads = 0

    @property
    def timestamp(self) -> datetime:
        self.timestamp_reads += 1
        return self._ts


def _probe_series(n: int = 1000) -> list[_ProbeCandle]:
    return [_ProbeCandle(BASE + timedelta(minutes=i), 100 + i) for i in range(n)]


def _scan_volume(bars, as_of) -> Decimal:
    if not bars:
        return Decimal("0")
    if as_of is None:
        return Decimal(str(bars[-1].volume.value))
    chosen = None
    for bar in bars:
        if bar.timestamp <= as_of:
            chosen = bar
        else:
            break
    return Decimal(str(chosen.volume.value)) if chosen is not None else Decimal("0")


class TestVolumeProviders:
    @pytest.mark.parametrize("offset", [-1, 0, 17, 999, 5000])
    def test_bar_volume_matches_scan(self, offset: int) -> None:
        bars = _probe_series(1000)
        provider = _bar_volume_provider({INST.instrument_id: bars})
        as_of = BASE + timedelta(minutes=offset)
        assert provider(INST, as_of) == _scan_volume(bars, as_of)

    def test_bar_volume_none_timestamp_is_last_bar(self) -> None:
        bars = _probe_series(10)
        provider = _bar_volume_provider({INST.instrument_id: bars})
        assert provider(INST, None) == Decimal(str(bars[-1].volume.value))

    def test_adv_matches_scan_window_mean(self) -> None:
        bars = _probe_series(100)
        provider = adv_provider_from_candles({INST.instrument_id: bars}, lookback=20)
        as_of = BASE + timedelta(minutes=55)
        window = bars[:56][-20:]
        expected = (
            sum((Decimal(str(b.volume.value)) for b in window), Decimal("0"))
            / Decimal(len(window))
        )
        assert provider(INST, as_of) == expected
        assert provider(INST, None) == (
            sum((Decimal(str(b.volume.value)) for b in bars[-20:]), Decimal("0")) / Decimal(20)
        )

    def test_providers_read_timestamps_once_not_per_call(self) -> None:
        bars = _probe_series(1000)
        by_id = {INST.instrument_id: bars}
        volume = _bar_volume_provider(by_id)
        adv = adv_provider_from_candles(by_id, lookback=20)
        as_of = BASE + timedelta(minutes=999)
        for _ in range(50):
            volume(INST, as_of)
            adv(INST, as_of)
        total_reads = sum(b.timestamp_reads for b in bars)
        # Two index builds (one per provider) + 3 probe reads per call
        # (100 calls) — O(n + calls), never O(n x calls).
        assert total_reads <= 2 * len(bars) + 3 * 100

    def test_provider_sees_appended_bars(self) -> None:
        bars = _probe_series(10)
        provider = _bar_volume_provider({INST.instrument_id: bars})
        assert provider(INST, None) == Decimal("109")
        bars.append(_ProbeCandle(BASE + timedelta(minutes=10), 777))
        assert provider(INST, None) == Decimal("777")
        assert provider(INST, BASE + timedelta(minutes=10)) == Decimal("777")


class _CountingList(list):
    def __init__(self) -> None:
        super().__init__()
        self.iterated = 0

    def __iter__(self):  # type: ignore[no-untyped-def]
        for item in super().__iter__():
            self.iterated += 1
            yield item


class _RecordingStrategy:
    strategy_id = "perf-recording"
    version = "1"

    def __init__(self) -> None:
        self.signals = _CountingList()  # type: ignore[assignment]
        self._bar = 0

    def on_bar(self, context, candle):
        self._bar += 1
        if self._bar == 1:
            self.signals.append(
                Signal(
                    instrument=candle.instrument, direction=OrderSide.BUY,
                    strength=1.0, quantity=Quantity(value=Decimal("10")),
                    reason="bar1", timestamp=candle.timestamp,
                )
            )
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill):
        pass


class TestCaptureRecordedCursor:
    def test_signals_are_not_rescanned_per_bar(self) -> None:
        strategy = _RecordingStrategy()
        candles = [_candle(i, close=str(100 + i)) for i in range(200)]
        result = BacktestEngine().run(strategy, candles)
        assert result.num_trades == 1
        assert result.fills[0]["price"] == 101.0  # bar 2's open (close=101)
        # One recorded signal, scanned once — not once per subsequent bar.
        assert strategy.signals.iterated <= 2

    def test_cross_instrument_signal_fills_at_original_bar(self) -> None:
        """A B signal recorded on an A bar queues at B's next capture, so it
        fills at the B bar after that — the pre-existing timing, not B's very
        next bar. The cursor must preserve this, not queue eagerly."""

        class CrossStrategy(_RecordingStrategy):
            def on_bar(self, context, candle):
                self._bar += 1
                if candle.instrument.instrument_id == INST.instrument_id and self._bar == 1:
                    self.signals.append(
                        Signal(
                            instrument=TCS, direction=OrderSide.BUY, strength=1.0,
                            quantity=Quantity(value=Decimal("10")),
                            reason="cross", timestamp=candle.timestamp,
                        )
                    )
                return None

        def bar(inst, minute: int, price: str) -> Candle:
            p = Price(value=Decimal(price))
            return Candle(
                instrument=inst, timeframe=Timeframe.M1,
                ohlc=OHLC(open=p, high=p, low=p, close=p),
                volume=Quantity(value=Decimal("1000")),
                timestamp=BASE + timedelta(minutes=minute),
            )

        data = [
            bar(INST, 0, "100"),   # A1: B signal recorded here
            bar(TCS, 1, "200"),    # B1: captured after this bar
            bar(INST, 2, "100"),   # A2
            bar(TCS, 3, "210"),    # B2: fills here at its open
            bar(TCS, 4, "220"),    # B3
        ]
        result = BacktestEngine().run(CrossStrategy(), data)
        assert result.num_trades == 1
        assert result.fills[0]["price"] == 210.0
        assert result.fills[0]["time"] == BASE + timedelta(minutes=3)


def _signal(inst, qty: str, reason: str, ts: datetime) -> Signal:
    return Signal(
        instrument=inst, direction=OrderSide.BUY, strength=1.0,
        quantity=Quantity(value=Decimal(qty)), reason=reason, timestamp=ts,
    )


def _bar(inst, minute: int, price: str) -> Candle:
    p = Price(value=Decimal(price))
    return Candle(
        instrument=inst, timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal("1000")),
        timestamp=BASE + timedelta(minutes=minute),
    )


class _ScriptedRecordingStrategy:
    """Recording-only strategy driven by a per-bar script of list mutations.

    ``script`` maps 1-based on_bar count (for candles of the script's
    instrument filter, or all candles when filter is None) to a callable
    mutating ``self.signals``. The protocol never promised append-only, so
    the bridge must match the old rescan semantics under clear/replace too.
    """

    strategy_id = "scripted-recording"
    version = "1"

    def __init__(self, script, inst_filter=None) -> None:
        self.signals: list[Signal] = []
        self._script = script
        self._filter = inst_filter
        self._bar = 0

    def on_bar(self, context, candle):
        if self._filter is not None and candle.instrument.instrument_id != self._filter:
            return None
        self._bar += 1
        action = self._script.get(self._bar)
        if action is not None:
            action(self.signals, candle)
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill):
        pass


class TestCaptureRecordedCursorValidation:
    """Reviewer blockers: shrink+regrow and same-length replacement between
    captures must not silently drop (or resurrect) signals."""

    def test_clear_and_regrow_bridges_all_new_signals_no_duplicates(self) -> None:
        def seed_old(signals, candle):
            for k in range(3):
                signals.append(_signal(INST, "10", f"old{k}", candle.timestamp))

        def clear_and_regrow(signals, candle):
            signals.clear()
            for k in range(4):
                signals.append(_signal(INST, "10", f"new{k}", candle.timestamp))

        strategy = _ScriptedRecordingStrategy({1: seed_old, 2: clear_and_regrow})
        data = [_bar(INST, i, str(100 + i)) for i in range(10)]
        result = BacktestEngine().run(strategy, data)
        # Old rescan semantics: 3 old (queued at bar 1) + 4 new = 7 trades,
        # filling at bars 2..8 opens, none duplicated.
        assert result.num_trades == 7
        assert [f["price"] for f in result.fills] == [
            101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0
        ]

    def test_same_length_replacement_of_unbridged_signal(self) -> None:
        def seed_old_b(signals, candle):
            signals.append(_signal(TCS, "10", "old-b", candle.timestamp))

        def replace_b(signals, candle):
            signals[0] = _signal(TCS, "30", "new-b", candle.timestamp)

        strategy = _ScriptedRecordingStrategy(
            {1: seed_old_b, 2: replace_b}, inst_filter=INST.instrument_id
        )
        data = [
            _bar(INST, 0, "100"),  # A1: old B signal recorded (unbridged-held)
            _bar(INST, 1, "100"),  # A2: same-length replacement with new B
            _bar(TCS, 2, "200"),   # B1: capture queues it
            _bar(TCS, 3, "210"),   # B2: fills at its open
            _bar(TCS, 4, "220"),
        ]
        result = BacktestEngine().run(strategy, data)
        assert result.num_trades == 1
        assert result.fills[0]["price"] == 210.0
        assert result.fills[0]["qty"] == 30.0  # the replacement, not the old 10

    def test_removed_unbridged_signal_is_not_queued_from_holdback(self) -> None:
        def seed_old_b(signals, candle):
            signals.append(_signal(TCS, "10", "old-b", candle.timestamp))

        def remove_and_add_a(signals, candle):
            signals.clear()
            signals.append(_signal(INST, "10", "new-a", candle.timestamp))

        strategy = _ScriptedRecordingStrategy(
            {1: seed_old_b, 2: remove_and_add_a}, inst_filter=INST.instrument_id
        )
        data = [
            _bar(INST, 0, "100"),  # A1: old B signal recorded (held, unbridged)
            _bar(INST, 1, "100"),  # A2: removed, replaced by an A signal
            _bar(TCS, 2, "200"),   # B1: must NOT queue the removed B signal
            _bar(INST, 3, "130"),  # A3: new A signal fills here
            _bar(TCS, 4, "210"),
        ]
        result = BacktestEngine().run(strategy, data)
        assert result.num_trades == 1
        assert "RELIANCE" in result.fills[0]["instrument"]
        assert result.fills[0]["price"] == 130.0


class TestProviderCacheIdentity:
    """Reviewer blockers: identity-keyed cache + probe fingerprint."""

    def test_new_list_same_length_replacement_rebuilds(self) -> None:
        bars = _probe_series(10)
        by_id = {INST.instrument_id: bars}
        provider = _bar_volume_provider(by_id)
        assert provider(INST, BASE + timedelta(minutes=4)) == Decimal("104")

        replacement = list(bars)
        replacement[4] = _ProbeCandle(BASE + timedelta(minutes=99), 9999)
        by_id[INST.instrument_id] = replacement

        # New list object, same length: identity must miss and rebuild. The
        # series is now unsorted, so the scan fallback breaks at the 99m bar
        # and the answer is bar 3's volume — not the stale-index 9999.
        assert provider(INST, BASE + timedelta(minutes=4)) == Decimal("103")

    def test_same_list_probe_point_mutation_rebuilds(self) -> None:
        bars = _probe_series(10)
        by_id = {INST.instrument_id: bars}
        provider = _bar_volume_provider(by_id)
        assert provider(INST, BASE + timedelta(minutes=9)) == Decimal("109")

        # In-place mutation at the last-bar probe point (timestamp moved).
        bars[-1] = _ProbeCandle(BASE + timedelta(minutes=99), 9999)

        # Rebuilt as unsorted → scan: at ts=9m the last matching bar is
        # minute 8 (vol 108); the stale index would have served 9999.
        assert provider(INST, BASE + timedelta(minutes=9)) == Decimal("108")
        assert provider(INST, None) == Decimal("9999")

    def test_adv_same_list_probe_mutation_rebuilds(self) -> None:
        bars = _probe_series(10)
        by_id = {INST.instrument_id: bars}
        provider = adv_provider_from_candles(by_id, lookback=20)
        as_of = BASE + timedelta(minutes=9)
        before = provider(INST, as_of)
        assert before == Decimal("104.5")  # mean of vols 100..109

        bars[-1] = _ProbeCandle(BASE + timedelta(minutes=99), 9999)

        # Scan fallback excludes the moved bar at ts=9m: mean of 100..108.
        expected = sum((Decimal(str(100 + i)) for i in range(9)), Decimal("0")) / Decimal(9)
        assert provider(INST, as_of) == expected


def test_bisect_right_sanity_for_index_shape() -> None:
    # Guards the documented index contract _candles_timestamp_index returns:
    # a plain list of timestamps in candle order (bisect-ready when sorted).
    candles = [_candle(i) for i in range(5)]
    index = _candles_timestamp_index({INST.instrument_id: candles})
    times = index[INST.instrument_id]
    assert times is not None
    assert bisect_right(times, BASE + timedelta(minutes=2)) == 3
