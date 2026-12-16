"""Increment 4a regressions (Findings 8/9, X7): scanner identity + clock.

Each test is named for the plan defect it locks:

* mixed-timeframe streaming must not relabel one timeframe's bars as another;
* insufficient warmup must never produce a match from a short buffer;
* SMA(20)/SMA(50) must keep distinct values in either order (149.5 vs 134.5,
  never collapsed onto the last same-name value);
* the snapshot window must anchor to bar/replay time, never wall-clock "now";
* ``HistoricalSeries`` must refuse candles whose timeframe contradicts the
  series label (the ``market.py:175-182`` validation gap).

Files in this tree build ``HistoricalSeries`` with intentionally mismatched
candles only in the dedicated domain tests below — nowhere else; the strict
validation must therefore not break the existing suite.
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
    Price,
    Quantity,
    ScannerDefinition,
    Timeframe,
)
from tradex_strategy.core.scanner import ScannerEngine


def _eq(symbol: str = "RELIANCE") -> Equity:
    return Equity.of("NSE", symbol)


def _candle(
    close: float,
    ts: datetime,
    *,
    timeframe: Timeframe = Timeframe.D1,
    symbol: str = "RELIANCE",
) -> Candle:
    return Candle(
        instrument=_eq(symbol),
        timeframe=timeframe,
        ohlc=OHLC(
            open=Price(value=Decimal(str(close - 1))),
            high=Price(value=Decimal(str(close + 1))),
            low=Price(value=Decimal(str(close - 1))),
            close=Price(value=Decimal(str(close))),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
    )


_BASE = datetime(2026, 1, 5, 9, 15, tzinfo=UTC)


class _RecordingMarket:
    """Provider that records (timeframe, start, end) and returns canned bars."""

    def __init__(self, candles: list[Candle] | None = None) -> None:
        self._candles = candles or []
        self.calls: list[tuple[Timeframe, datetime, datetime]] = []

    def history(self, instrument, timeframe, start, end) -> HistoricalSeries:
        self.calls.append((timeframe, start, end))
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=list(self._candles),
            start=start,
            end=end,
        )


#: Fixed snapshot anchor for fixtures that exercise the provider path.
#: Snapshot-only scans (no streamed bar) anchor to this explicit ``as_of``
#: — the composition-root opt-in — never to a hidden wall clock.
_ANCHOR = datetime(2026, 3, 2, 9, 15, tzinfo=UTC)


def _engine(market: _RecordingMarket, *, anchored: bool = True) -> ScannerEngine:
    return ScannerEngine(
        market=market,
        min_call_interval=0.0,
        as_of=_ANCHOR if anchored else None,
    )


# ---------------------------------------------------------------------------
# F8/X7: streaming buffers are keyed by instrument + timeframe
# ---------------------------------------------------------------------------


def test_m1_stream_does_not_serve_d1_scan() -> None:
    """Report 2 F8 probe: one M1 candle must not make a D1 scan match."""
    market = _RecordingMarket()
    engine = _engine(market)
    engine.consume(_candle(250.0, _BASE, timeframe=Timeframe.M1))
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=200.0)],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    # The D1 buffer is empty, so the engine must ask the provider for D1
    # bars — and the provider has none — instead of relabelling the M1 bar.
    assert market.calls, "D1 scan never consulted the provider behind an M1 stream"
    assert market.calls[0][0] is Timeframe.D1
    assert results == []


def test_explicit_as_of_enables_snapshot_fetch() -> None:
    """The opt-in anchor is the sanctioned live-snapshot path (X7): with
    it, an empty buffer fetches ending at the anchor, deterministically."""
    bars = [_candle(120.0, _ANCHOR - timedelta(days=i)) for i in range(10)]
    market = _RecordingMarket(bars)
    engine = _engine(market)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=100.0)],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert market.calls
    _, start, end = market.calls[0]
    assert end == _ANCHOR
    assert start == _ANCHOR - timedelta(days=engine._window_days)
    assert len(results) == 1


def test_mixed_timeframe_stream_keeps_buffers_separate() -> None:
    market = _RecordingMarket()
    engine = _engine(market)
    m1 = _BASE
    engine.consume(_candle(101.0, m1, timeframe=Timeframe.M1))
    engine.consume(_candle(102.0, m1 + timedelta(minutes=1), timeframe=Timeframe.M1))
    engine.consume(_candle(55.0, m1, timeframe=Timeframe.D1))
    engine.consume(_candle(56.0, m1 + timedelta(days=1), timeframe=Timeframe.D1))

    d1 = engine._history(_eq(), Timeframe.D1)
    m1_series = engine._history(_eq(), Timeframe.M1)

    assert d1.timeframe is Timeframe.D1
    assert [float(c.ohlc.close.value) for c in d1.candles] == [55.0, 56.0]
    assert m1_series.timeframe is Timeframe.M1
    assert [float(c.ohlc.close.value) for c in m1_series.candles] == [101.0, 102.0]
    assert market.calls == [], "both timeframes served from their own buffer"


# ---------------------------------------------------------------------------
# F8: warmup — a buffer shorter than the indicator needs cannot match
# ---------------------------------------------------------------------------


def test_insufficient_warmup_never_matches_and_fetches_history() -> None:
    """One streamed D1 bar cannot warm SMA(50); the provider must be asked."""
    provider_bars = [
        _candle(120.0, _ANCHOR - timedelta(days=60 - i)) for i in range(60)
    ]
    market = _RecordingMarket(provider_bars)
    engine = _engine(market)
    # The one streamed bar sits after the provider window: merged history
    # is 60 provider bars + this tail, and SMA(50) reads the last 50.
    engine.consume(_candle(120.0, _ANCHOR))
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 50}, operator=">", threshold=100.0)
        ],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert market.calls, "short buffer served a warmup-needing scan without history"
    assert len(results) == 1
    # The provider's value (120.0), not the single streamed bar's price.
    assert results[0].indicator_values["sma"] == pytest.approx(120.0)


def test_short_buffer_without_history_yields_no_match() -> None:
    market = _RecordingMarket()
    engine = _engine(market)
    engine.consume(_candle(999.0, _BASE))
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 50}, operator=">", threshold=100.0)
        ],
        timeframe=Timeframe.D1,
    )
    assert engine.run(definition) == []


def test_history_merges_with_short_buffer_not_replaced() -> None:
    """Provider history below the streamed tail is merged, in time order."""
    older = [_candle(100.0, _ANCHOR - timedelta(days=54 - i)) for i in range(55)]
    market = _RecordingMarket(older)
    engine = _engine(market)
    tail_ts = _ANCHOR
    engine.consume(_candle(200.0, tail_ts))
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 50}, operator=">", threshold=100.0)
        ],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert len(results) == 1
    # (49*100 + 200) / 50 == 102.0 — only true if history and tail merged.
    assert results[0].indicator_values["sma"] == pytest.approx(102.0)


# ---------------------------------------------------------------------------
# X7: snapshot window anchored to bar/replay time, never datetime.now(UTC)
# ---------------------------------------------------------------------------


def test_snapshot_window_anchored_to_streamed_bar_time() -> None:
    market = _RecordingMarket()
    engine = _engine(market, anchored=False)
    bar_time = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    engine.consume(_candle(250.0, bar_time, timeframe=Timeframe.M1))
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
        timeframe=Timeframe.D1,
    )
    engine.run(definition)
    assert market.calls, "expected a snapshot history fetch"
    _, start, end = market.calls[0]
    assert end == bar_time, "snapshot window must end at bar time, not wall clock"
    assert start == bar_time - timedelta(days=engine._window_days)


def test_snapshot_window_without_any_bar_uses_no_wall_clock() -> None:
    """With no streamed bar and no explicit anchor there is nothing to
    anchor to: skip the fetch and degrade to an empty series.

    Determinism (Report 1 E3 / Report 2 X7): replaying the same bars must
    produce the same scan regardless of when it runs. A wall-clock window
    can serve *future* bars relative to bar time, so an unanchored engine
    must never invent one. Live snapshot scans opt in via ``as_of``.
    """
    market = _RecordingMarket([_candle(500.0, _BASE)])
    engine = _engine(market, anchored=False)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert market.calls == [], "snapshot fetch used a wall-clock window"
    assert results == []


# ---------------------------------------------------------------------------
# F9: indicator identity by normalized name + parameters
# ---------------------------------------------------------------------------


def _sma_candles() -> list[Candle]:
    closes = [124.5] * 30 + [149.5] * 20
    return [
        _candle(c, _ANCHOR - timedelta(days=49 - i))
        for i, c in enumerate(closes)
    ]


def _sma_definition(periods: tuple[int, ...]) -> ScannerDefinition:
    return ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": p}, operator=">", threshold=0.0)
            for p in periods
        ],
        timeframe=Timeframe.D1,
    )


@pytest.mark.parametrize("periods", [(20, 50), (50, 20)])
def test_sma20_and_sma50_do_not_collapse(periods: tuple[int, ...]) -> None:
    market = _RecordingMarket(_sma_candles())
    engine = _engine(market)
    results = engine.run(_sma_definition(periods))
    assert len(results) == 1
    values = results[0].indicator_values
    assert values["sma_period_20"] == pytest.approx(149.5)
    assert values["sma_period_50"] == pytest.approx(134.5)
    # Each condition was tested against its own value: SMA50 (134.5) fails
    # a >140 threshold while SMA20 (149.5) passes it — in either order.
    strict = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 50}, operator=">", threshold=140.0),
            Condition(name="sma", params={"period": 20}, operator=">", threshold=140.0),
        ],
        timeframe=Timeframe.D1,
    )
    if periods == (50, 20):
        strict.conditions.reverse()
    strict_results = engine.run(strict)
    assert len(strict_results) == 1
    assert strict_results[0].score == pytest.approx(0.5)
    assert strict_results[0].matched_conditions == ["sma_period_20"]


def test_single_param_indicator_keeps_legacy_name_key() -> None:
    market = _RecordingMarket(_sma_candles())
    engine = _engine(market)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 20}, operator=">", threshold=0.0)
        ],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert results[0].indicator_values == {"sma": pytest.approx(149.5)}


def test_duplicate_identical_conditions_do_not_inflate_score() -> None:
    """Report 2 X8: matched_conditions name-duplicates inflate the score.

    Exact duplicates are now rejected at validation (see
    ``test_exact_duplicate_conditions_are_rejected_by_validator``); this
    pins the engine half directly — ``_evaluate`` never lists one identity
    twice and never lets a repeated name raise the score.
    """
    market = _RecordingMarket(_sma_candles())
    engine = _engine(market)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 20}, operator=">", threshold=0.0),
            Condition(name="sma", params={"period": 20}, operator=">", threshold=0.0),
            Condition(name="close", operator="<", threshold=0.0),
        ],
        timeframe=Timeframe.D1,
    )
    series = engine._history(_eq(), Timeframe.D1, required_bars=1)
    result = engine._evaluate(_eq(), series, definition.conditions)
    assert result.matched_conditions == ["sma"]
    assert result.score == pytest.approx(2 / 3)


def test_duplicate_name_with_different_params_is_disambiguated_not_rejected() -> None:
    """Plan 4a: 'reject or disambiguate repeated names' — SMA20+SMA50 is a
    legitimate scan, so the engine disambiguates by normalized parameters."""
    from tradex_strategy.core.spec_validator import validate_scanner_definition

    definition = _sma_definition((20, 50))
    assert validate_scanner_definition(definition) == []


def test_exact_duplicate_conditions_are_rejected_by_validator() -> None:
    from tradex_strategy.core.spec_validator import validate_scanner_definition

    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 20}, operator=">", threshold=1.0),
            Condition(name="sma", params={"period": 20}, operator=">", threshold=1.0),
        ],
        timeframe=Timeframe.D1,
    )
    problems = validate_scanner_definition(definition)
    assert problems, "exact duplicate conditions must be rejected"


def test_same_name_different_thresholds_both_evaluated() -> None:
    """Same indicator+params, different operator/threshold: two real tests."""
    market = _RecordingMarket(_sma_candles())
    engine = _engine(market)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[
            Condition(name="sma", params={"period": 20}, operator=">", threshold=140.0),
            Condition(name="sma", params={"period": 20}, operator="<", threshold=140.0),
        ],
        timeframe=Timeframe.D1,
    )
    results = engine.run(definition)
    assert len(results) == 1
    assert results[0].score == pytest.approx(0.5)
    assert results[0].matched_conditions == ["sma"]


# ---------------------------------------------------------------------------
# Domain: HistoricalSeries candle-timeframe validation (market.py:175-182)
# ---------------------------------------------------------------------------


def test_historical_series_rejects_mismatched_candle_timeframe() -> None:
    with pytest.raises(ValueError, match="timeframe"):
        HistoricalSeries(
            instrument=_eq(),
            timeframe=Timeframe.D1,
            candles=[_candle(100.0, _BASE, timeframe=Timeframe.M1)],
            start=_BASE,
            end=_BASE,
        )


def test_historical_series_accepts_empty_and_matching_candles() -> None:
    empty = HistoricalSeries(
        instrument=_eq(), timeframe=Timeframe.D1, candles=[], start=_BASE, end=_BASE
    )
    assert len(empty) == 0
    matching = HistoricalSeries(
        instrument=_eq(),
        timeframe=Timeframe.D1,
        candles=[_candle(100.0, _BASE)],
        start=_BASE,
        end=_BASE,
    )
    assert len(matching) == 1


def test_historical_series_resample_window_follows_bucketed_candles() -> None:
    """X8 corollary: resample must not preserve a window the buckets cropped."""
    candles = [
        _candle(100.0 + i, _BASE + timedelta(minutes=i), timeframe=Timeframe.M1)
        for i in range(10)
    ]
    start = _BASE - timedelta(days=1)
    end = _BASE + timedelta(days=1)
    series = HistoricalSeries(
        instrument=_eq(), timeframe=Timeframe.M1, candles=candles, start=start, end=end
    )
    daily = series.resample(Timeframe.D1)
    assert daily.candles, "expected one daily bucket"
    assert daily.start == daily.candles[0].timestamp
    assert daily.end == daily.candles[-1].timestamp
