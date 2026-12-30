"""Scanner timeframe threading (P0) and the scanner decision clock (T07).

A ScannerDefinition declares the bar timeframe it evaluates on.
The default (D1) preserves the engine's historical daily-scan
behaviour; an intraday definition must make the engine fetch and
evaluate that timeframe, and the scan cache must key on it.

The second half of this file is about the **decision clock** — the
instant a scan is decided at.  Every bar that reaches a decision must
be stamped at or before that instant: the provider history *and* the
streamed warm buffer alike.  The anchor must also mean the same thing
however it was spelled, so an aware timestamp and its naive IST
equivalent produce one answer and not two.

Five of the nine cases below run against the **recorded** datalake,
which is the only market data this repository has.  Nothing here
invents a price, a volume or a timestamp: every bar a test asserts on
is a bar that was recorded.  The other four —
``test_definition_defaults_to_d1``, ``test_engine_fetches_definition_timeframe``,
``test_default_definition_still_fetches_d1`` and
``test_cache_key_separates_timeframes`` — build their engine on the local
``_RecordingMarket`` (which returns no candles at all) and read no lake, so
they assert on any checkout, recorded data or not.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from tradex_domain import (
    Condition,
    Equity,
    HistoricalSeries,
    Instrument,
    ScannerDefinition,
    Timeframe,
)
from tradex_domain.timezones import IST_ZONE
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_strategy.core.scanner import ScannerEngine

# The decision-clock API (``ScannerClockUnavailableError``,
# ``ScannerDataUnavailableError``, ``bar_wall_time``) is imported *inside* the
# cases that use it rather than at module scope, so this file still collects
# against a tree that predates it.  That is what makes the baseline red proof
# legible: each case fails on the missing behaviour, instead of the whole
# module failing to import and taking the other cases with it.

#: Explicit snapshot anchor (Increment 4a/X7).
_ANCHOR = datetime(2026, 3, 2, 9, 15, tzinfo=UTC)

#: The decision instant the recorded-lake cases are pinned at: 2026-09-30
#: 15:30 IST, inside the recorded coverage.  Measured against the lake on
#: the day this was written: RELIANCE's daily close that day is 1186.0 and
#: TCS's is 2055.7, and the next recorded RELIANCE session (2026-10-01)
#: closes at 1170.4 — a different number, which is what makes the
#: warm-buffer case below falsifiable.
_DECISION = datetime(2026, 9, 30, 15, 30)

#: The same instant spelled with an offset.
_DECISION_AWARE = datetime(2026, 9, 30, 15, 30, tzinfo=IST_ZONE)

#: The same instant spelled in UTC.
_DECISION_UTC = datetime(2026, 9, 30, 10, 0, tzinfo=UTC)


def _eq(symbol: str = "RELIANCE") -> Equity:
    return Equity.of("NSE", symbol)


class _RecordingMarket:
    """Provider that records the timeframe of every history call."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, Timeframe]] = []

    def history(self, instrument, timeframe, start, end) -> HistoricalSeries:
        self.calls.append((instrument, timeframe))
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=[],
            start=start,
            end=end,
        )


def _condition() -> Condition:
    return Condition(name="close", params={}, operator=">", threshold=1.0)


# ---------------------------------------------------------------------------
# Decision clock, over the recorded datalake
# ---------------------------------------------------------------------------


def _recorded_lake_or_skip() -> None:
    """Skip when there is no recorded datalake to read.

    An environment guard, not an acceptance escape: the lake is gitignored and is
    the only market data this repository has.  It guards the lake and nothing
    else, so it lives on the seam that reads it (``_lake``) rather than autouse
    over the file: measured 2026-12-10 (ledger §37), four of this file's nine
    cases build their engine on ``_RecordingMarket`` and read no lake, so an
    autouse guard skipped assertions that pass on a machine with no ``data/``.

    A scan that returns nothing because nothing matched is still a *result* —
    the cases below assert it; a scan with no lake to read is not.
    """
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root

    if not ParquetStorage(datalake_root()).symbols():
        pytest.skip("no recorded datalake")


def _lake(symbols: list[str], start: datetime, end: datetime):
    """A bulk-prefetch provider over the recorded datalake."""
    from tradex_market_data.market_provider import BulkPrefetchMarketProvider

    _recorded_lake_or_skip()
    return BulkPrefetchMarketProvider(symbols, start, end)


def _seed_short_lake(tmp_path, monkeypatch) -> None:
    """Point the datalake at five RELIANCE sessions ending 2026-06-30.

    The real lake keeps growing, so it cannot promise that a window is empty.
    """
    script = Path(__file__).resolve().parents[2] / "trading/scripts/seed_e2e_datalake.py"
    spec = importlib.util.spec_from_file_location("seed_e2e_datalake", script)
    assert spec is not None and spec.loader is not None
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    days = seed._session_days(date(2026, 6, 30), 5)
    ParquetStorage(tmp_path).upsert(seed._bars("RELIANCE", days, seed.DEFAULT_SEED))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))


def _digest(results) -> list[tuple]:
    """The part of a scan result a decision is made of."""
    return [
        (
            r.instrument.symbol,
            r.score,
            tuple(r.matched_conditions),
            dict(r.indicator_values),
        )
        for r in results
    ]


def _wall(candle) -> datetime:
    """The bar's stamp as a naive IST wall time, asserted to be there.

    Imported lazily for the same reason the decision-clock exceptions are:
    this file still collects against a tree that predates the API, so each
    case fails on the missing behaviour instead of the module failing to
    import.
    """
    from tradex_strategy.core.scanner import bar_wall_time

    stamp = bar_wall_time(candle)
    assert stamp is not None, "a recorded bar always carries a timestamp"
    return stamp


def test_an_aware_anchor_and_its_naive_ist_equivalent_agree() -> None:
    """The anchor is normalized once, so both spellings are one instant.

    F5: the aware spelling used to raise ``TypeError: can't compare
    offset-naive and offset-aware datetimes`` the first time a recorded
    bar was compared with it — the recorded bars are naive IST and the
    anchor was not.
    """
    definition = ScannerDefinition(
        universe=[_eq("RELIANCE"), _eq("TCS")],
        conditions=[Condition(name="close", params={}, operator=">", threshold=1000.0)],
    )
    digests = []
    for anchor in (_DECISION, _DECISION_AWARE, _DECISION_UTC):
        market = _lake(
            ["RELIANCE", "TCS"],
            _DECISION - timedelta(days=60),
            _DECISION,
        )
        engine = ScannerEngine(
            market=market,
            min_call_interval=0.0,
            as_of=anchor,
            require_decision_clock=True,
        )
        digests.append(_digest(engine.run(definition)))

    assert digests[0] == digests[1] == digests[2]
    assert [entry[0] for entry in digests[0]] == ["RELIANCE", "TCS"]


def test_a_definition_no_recorded_symbol_meets_returns_an_empty_result() -> None:
    """Real data, a real definition, no match: an empty list, not an error.

    The threshold is the only thing invented here, and it is invented
    *above* the market: no recorded close in this window reaches it, so
    the conditions genuinely fail.  The second half of the case reads the
    same window with a threshold the market does meet, which is what
    makes the empty result honest rather than a disguised "there was no
    data to look at".
    """
    market = _lake(
        ["RELIANCE", "TCS"],
        _DECISION - timedelta(days=60),
        _DECISION,
    )
    engine = ScannerEngine(
        market=market,
        min_call_interval=0.0,
        as_of=_DECISION,
        require_decision_clock=True,
    )
    universe: list[Instrument] = [_eq("RELIANCE"), _eq("TCS")]

    unmet = ScannerDefinition(
        universe=universe,
        conditions=[Condition(name="close", params={}, operator=">", threshold=100_000.0)],
    )
    assert engine.run(unmet) == []

    met = ScannerDefinition(
        universe=universe,
        conditions=[Condition(name="close", params={}, operator=">", threshold=1000.0)],
    )
    assert [r.instrument.symbol for r in engine.run(met)] == ["RELIANCE", "TCS"]


def test_a_bar_consumed_after_the_decision_instant_does_not_change_the_scan() -> None:
    """F19: the warm buffer is bounded by the decision instant too.

    The buffer is a source of bars like any other.  A bar stamped after
    the decision instant is not in the past of that decision, so it must
    not reach the scan — otherwise the same question has two answers
    depending on whether the buffer happened to be warm enough to serve
    it.
    """
    market = _lake(
        ["RELIANCE"],
        _DECISION - timedelta(days=120),
        _DECISION + timedelta(days=10),
    )
    series = market.history(
        _eq("RELIANCE"),
        Timeframe.D1,
        _DECISION - timedelta(days=120),
        _DECISION + timedelta(days=10),
    )
    bars = list(series.candles)
    at_or_before = [b for b in bars if _wall(b) <= _DECISION]
    after = [b for b in bars if _wall(b) > _DECISION]
    assert at_or_before and after, (
        "the recorded lake must straddle the decision instant for this case "
        "to mean anything"
    )

    # A 20-period SMA needs 21 bars, so the buffer is deep enough to serve
    # the scan on its own when it is allowed to.
    definition = ScannerDefinition(
        universe=[_eq("RELIANCE")],
        conditions=[
            Condition(name="sma", params={"period": 20}, operator=">", threshold=0.0)
        ],
    )
    baseline = ScannerEngine(
        market=market,
        min_call_interval=0.0,
        as_of=_DECISION,
        require_decision_clock=True,
    ).run(definition)
    assert baseline, "the recorded window must produce a result"

    engine = ScannerEngine(
        market=market,
        min_call_interval=0.0,
        as_of=_DECISION,
        require_decision_clock=True,
    )
    for candle in at_or_before[-21:] + after[:1]:
        engine.consume(candle)
    buffered = engine.run(definition)

    assert _digest(buffered) == _digest(baseline)
    # And the later bar is not in the history the decision was made on.
    served = engine._history(_eq("RELIANCE"), Timeframe.D1, required_bars=21)
    assert served.candles
    assert max(_wall(c) for c in served.candles) <= _DECISION


def test_a_scan_with_no_decision_clock_is_an_explicit_error() -> None:
    """No anchor and nothing streamed: an error, not a successful empty scan.

    "Nothing matched" and "there was nothing to match" are different
    statements, and only one of them is true at a time.
    """
    from tradex_strategy.core.scanner import ScannerClockUnavailableError

    market = _lake(
        ["RELIANCE"],
        _DECISION - timedelta(days=60),
        _DECISION,
    )
    engine = ScannerEngine(
        market=market,
        min_call_interval=0.0,
        require_decision_clock=True,
    )
    definition = ScannerDefinition(
        universe=[_eq("RELIANCE")],
        conditions=[_condition()],
    )
    with pytest.raises(ScannerClockUnavailableError) as excinfo:
        engine.run(definition)
    assert "no decision clock" in str(excinfo.value)


def test_a_scan_that_reads_no_market_data_is_an_explicit_error(
    tmp_path, monkeypatch
) -> None:
    """A window the lake does not cover is an error, not an empty.

    2027-01-15 is past the last seeded session (2026-06-30), so there is
    nothing in the window to decide on.
    """
    from tradex_strategy.core.scanner import ScannerDataUnavailableError

    outside = datetime(2027, 1, 15, 15, 30)
    _seed_short_lake(tmp_path, monkeypatch)
    market = _lake(
        ["RELIANCE"],
        outside - timedelta(days=60),
        outside,
    )
    engine = ScannerEngine(
        market=market,
        min_call_interval=0.0,
        as_of=outside,
        require_decision_clock=True,
    )
    definition = ScannerDefinition(
        universe=[_eq("RELIANCE")],
        conditions=[_condition()],
    )
    with pytest.raises(ScannerDataUnavailableError) as excinfo:
        engine.run(definition)
    assert "no market data" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Timeframe threading (P0)
# ---------------------------------------------------------------------------


def test_definition_defaults_to_d1() -> None:
    definition = ScannerDefinition(universe=[_eq()])
    assert definition.timeframe is Timeframe.D1


def test_engine_fetches_definition_timeframe() -> None:
    market = _RecordingMarket()
    engine = ScannerEngine(market=market, min_call_interval=0.0, as_of=_ANCHOR)
    definition = ScannerDefinition(
        universe=[_eq()],
        conditions=[_condition()],
        timeframe=Timeframe.M5,
    )
    engine.run(definition)
    assert market.calls, "engine never called the provider"
    assert all(tf is Timeframe.M5 for _, tf in market.calls)


def test_default_definition_still_fetches_d1() -> None:
    market = _RecordingMarket()
    engine = ScannerEngine(market=market, min_call_interval=0.0, as_of=_ANCHOR)
    engine.run(ScannerDefinition(universe=[_eq()], conditions=[_condition()]))
    assert market.calls
    assert all(tf is Timeframe.D1 for _, tf in market.calls)


def test_cache_key_separates_timeframes() -> None:
    """A D1 scan and an M5 scan of the same definition must not share
    a cache entry — both hit the provider."""
    market = _RecordingMarket()
    engine = ScannerEngine(market=market, min_call_interval=0.0, as_of=_ANCHOR)
    shared = dict(universe=[_eq()], conditions=[_condition()])
    engine.run(ScannerDefinition(timeframe=Timeframe.D1, **shared))
    engine.run(ScannerDefinition(timeframe=Timeframe.M5, **shared))
    timeframes = {tf for _, tf in market.calls}
    assert timeframes == {Timeframe.D1, Timeframe.M5}
