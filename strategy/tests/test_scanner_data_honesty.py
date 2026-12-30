"""What a strict scan says when it could not answer (T07 review, findings 1-3).

The decision-clock work (T07) made a strict scan refuse to report "nothing
matched" when there was nothing to match.  Three ways that promise did not
hold, each pinned below:

1. **The availability check was aggregate.** A scan counted the *total* bars it
   read, so one instrument with data made a hundred dead instruments invisible:
   the response said "these are the matches" and never said how much of the
   universe it had actually been able to look at.

2. **A failed read was reported as an empty window.** ``_history`` deliberately
   degrades a symbol whose provider read raised — that absorption is documented
   at its own site and stays.  What was wrong is what the scan then *said*: a
   window the datalake cannot answer and a read that failed are different
   statements, and the route mapped both to the same 422, blaming the client for
   its own dependency being down.

3. **An empty universe escaped the strict check entirely** — a degraded
   membership list produced a successful scan of nothing.

Nothing here invents a price, a volume or a timestamp.  Every bar asserted on
comes from the recorded datalake.  The only injected thing is a *failing
dependency* (a provider whose ``history()`` raises), which is not synthetic
market data: it fabricates no bar, it withholds one.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from tradex_domain import Condition, Equity, ScannerDefinition
from tradex_domain.errors import SDKError
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_strategy.core.scanner import ScannerEngine

# The coverage/availability API is imported *inside* the cases that use it, so
# this module collects against a tree that predates it and each case fails on
# the missing behaviour rather than the whole file failing to import.  Same
# convention as ``test_scanner_timeframe.py``.

#: 2026-09-30 15:30 IST — inside the recorded coverage (measured: RELIANCE's
#: daily close that session is 1186.0, TCS's is 2055.7).
_DECISION = datetime(2026, 9, 30, 15, 30)

#: The same window the recorded lake answers.
_WINDOW = (_DECISION - timedelta(days=60), _DECISION)

#: A price floor both recorded symbols clear, so a missing result means
#: "could not be read" rather than "did not match".
_FLOOR = 1000.0


def _recorded_lake_or_skip() -> None:
    """Skip when there is no recorded datalake to read.

    An environment guard, not an acceptance escape: the lake is gitignored and
    is the only market data this repository has.  It guards the lake and nothing
    else, so it lives on the seam that reads it (``_lake``) rather than autouse
    over the file: measured 2026-12-10 (ledger §36), run from a cwd with no
    ``data/`` an autouse guard skipped every case in the file, four of which read
    no lake at all, so the file reported green while asserting nothing.
    """
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root

    if not ParquetStorage(datalake_root()).symbols():
        pytest.skip("no recorded datalake")


def _lake(symbols: list[str]):
    from tradex_market_data.market_provider import BulkPrefetchMarketProvider

    _recorded_lake_or_skip()
    return BulkPrefetchMarketProvider(symbols, *_WINDOW)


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


def _engine(market, *, strict: bool = True) -> ScannerEngine:
    return ScannerEngine(
        market,
        min_call_interval=0.0,
        as_of=_DECISION,
        require_decision_clock=strict,
    )


def _definition(symbols: list[str]) -> ScannerDefinition:
    return ScannerDefinition(
        universe=[Equity.of("NSE", s) for s in symbols],
        conditions=[Condition(name="close", params={}, operator=">", threshold=_FLOOR)],
    )


class _RaisingProvider:
    """A dependency whose every read fails.

    Deliberately *not* a data fake: it returns no bars and invents none.  The
    point of the case is what the scan says when the read it made blew up.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    def history(self, instrument, timeframe, start, end):
        self.calls.append(getattr(instrument, "symbol", str(instrument)))
        raise SDKError("provider down")


class _PartialFailureProvider:
    """The real lake, with one symbol's read made to fail."""

    def __init__(self, inner, failing: set[str]) -> None:
        self._inner = inner
        self._failing = failing

    def history(self, instrument, timeframe, start, end):
        symbol = getattr(instrument, "symbol", str(instrument))
        if symbol in self._failing:
            raise SDKError("provider down")
        return self._inner.history(instrument, timeframe, start, end)


# ---------------------------------------------------------------------------
# 1. Per-instrument coverage, not an aggregate bar count
# ---------------------------------------------------------------------------


def test_one_instrument_with_data_does_not_hide_a_dead_one() -> None:
    """A dead symbol in a universe that otherwise answers must be reported.

    Red before the fix as a missing statement: the scan read 21 bars for
    RELIANCE, 0 for the symbol with no recorded partition, summed them, saw a
    nonzero total, and said nothing about the half of the universe it never
    looked at.
    """
    engine = _engine(_lake(["RELIANCE", "NOTAREALSYM"]))
    results = engine.run(_definition(["RELIANCE", "NOTAREALSYM"]))

    # The live half of the universe still answers normally.
    assert [r.instrument.symbol for r in results] == ["RELIANCE"]

    coverage = engine.scan_coverage
    assert coverage["instruments"] == 2
    assert coverage["with_data"] == 1
    assert coverage["without_data"] == 1
    assert coverage["symbols_without_data"] == ["NOTAREALSYM"]
    # Nothing failed here: the partition is simply absent from the window.
    assert coverage["reads_failed"] == 0
    assert coverage["symbols_read_failed"] == []


def test_an_all_dead_universe_still_raises(tmp_path, monkeypatch) -> None:
    """The behaviour the T07 suite already pinned, kept intact.

    **This case passed before the fix as well** — it is a regression guard
    against the per-instrument rewrite turning "no data anywhere" back into a
    successful empty scan, not proof of the fix.  2027-01-15 is past the last
    seeded session (2026-06-30), so the window genuinely holds nothing and no
    read raised.
    """
    from tradex_strategy.core.scanner import ScannerDataUnavailableError

    outside = datetime(2027, 1, 15, 15, 30)
    from tradex_market_data.market_provider import BulkPrefetchMarketProvider

    _seed_short_lake(tmp_path, monkeypatch)
    engine = ScannerEngine(
        BulkPrefetchMarketProvider(["RELIANCE"], outside - timedelta(days=60), outside),
        min_call_interval=0.0,
        as_of=outside,
        require_decision_clock=True,
    )
    with pytest.raises(ScannerDataUnavailableError) as excinfo:
        engine.run(_definition(["RELIANCE"]))
    assert "no market data" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 2. A read that raised is not a window that was empty
# ---------------------------------------------------------------------------


def test_a_failing_read_is_not_reported_as_an_empty_window() -> None:
    """Provider failure and absent coverage are different statements.

    Red before the fix as the *wrong* exception: the scan raised
    ``ScannerDataUnavailableError`` ("no market data for the requested
    window"), which the scanner route forwards as a 422 — telling the client
    its instant was unanswerable when the thing that failed was the read.
    """
    from tradex_strategy.core.scanner import (
        ScannerDataUnavailableError,
        ScannerProviderUnavailableError,
    )

    market = _RaisingProvider()
    engine = _engine(market)
    with pytest.raises(ScannerProviderUnavailableError) as excinfo:
        engine.run(_definition(["RELIANCE"]))

    message = str(excinfo.value)
    assert market.calls == ["RELIANCE"], "the read the case depends on never happened"
    # Not the client-error spelling, and not a subclass that would let the
    # route's 422 arm swallow it back.
    assert not isinstance(excinfo.value, ScannerDataUnavailableError)
    assert "no market data for the requested window" not in message
    assert "RELIANCE" in message
    assert engine.scan_coverage["reads_failed"] == 1


def test_a_read_that_fails_next_to_one_that_answered_degrades_and_says_so() -> None:
    """Partial failure keeps the documented per-symbol degradation.

    Absorbing one symbol's failure is the existing contract (see the long
    comment at the ``_history`` handler); the fix is that the scan no longer
    keeps the absorption quiet.  Red before the fix as a missing statement.
    """
    market = _PartialFailureProvider(_lake(["RELIANCE", "TCS"]), {"TCS"})
    engine = _engine(market)
    results = engine.run(_definition(["RELIANCE", "TCS"]))

    assert [r.instrument.symbol for r in results] == ["RELIANCE"]
    coverage = engine.scan_coverage
    assert coverage["instruments"] == 2
    assert coverage["with_data"] == 1
    assert coverage["reads_failed"] == 1
    assert coverage["symbols_read_failed"] == ["TCS"]


def test_a_universe_that_lists_one_name_twice_counts_it_twice_or_never() -> None:
    """A distinct-key ``reads_failed`` beside entry counts, and the mix lies.

    Measured 2026-12-10 (ledger §36): with ``[RELIANCE, RELIANCE]`` and every
    read raising, the block said ``instruments: 2, with_data: 0,``
    ``without_data: 2, reads_failed: 1`` and served ``symbols_without_data:
    ['RELIANCE', 'RELIANCE']``.  The ``scan_coverage`` and ``_coverage``
    docstrings told a caller to read ``without_data - reads_failed`` as "empty
    for market reasons", which there yields 1: a claim about the exchange that
    nothing in the scan established.
    """
    from tradex_strategy.core.scanner import ScannerProviderUnavailableError

    engine = _engine(_RaisingProvider())
    with pytest.raises(ScannerProviderUnavailableError) as excinfo:
        engine.run(_definition(["RELIANCE", "RELIANCE"]))
    coverage = engine.scan_coverage
    assert coverage["instruments"] == 2
    assert coverage["without_data"] == 2
    # was 1: a set, while every other key here counts entries
    assert coverage["reads_failed"] == 2
    assert coverage["without_data"] - coverage["reads_failed"] == 0
    assert coverage["with_data"] + coverage["without_data"] == coverage["instruments"]
    assert coverage["symbols_truncated"] is False
    # The refusal text carries the same arithmetic, so the two cannot drift.
    assert "history read failed for 2 of 2 instrument(s)" in str(excinfo.value)


def test_the_served_clock_is_the_instant_the_scan_ran_at() -> None:
    """``coverage.decision_clock`` is on the wire and was asserted by nothing."""
    from tradex_strategy.core.scanner import ScannerProviderUnavailableError

    engine = _engine(_RaisingProvider())
    with pytest.raises(ScannerProviderUnavailableError):
        engine.run(_definition(["RELIANCE"]))
    assert engine.scan_coverage["decision_clock"] == _DECISION.isoformat()


# ---------------------------------------------------------------------------
# 3. An empty universe
# ---------------------------------------------------------------------------


def test_a_strict_scan_of_an_empty_universe_is_not_a_successful_empty_scan() -> None:
    """Nothing was examined, so "no instrument matched" was never established.

    Red before the fix as a silent success: ``run()`` returned ``[]``, and the
    scanner route turned that into HTTP 200 with ``"results": []`` — a
    degraded membership list was indistinguishable from a market with no
    setups in it.
    """
    from tradex_strategy.core.scanner import ScannerUniverseUnavailableError

    engine = _engine(_lake(["RELIANCE"]))
    with pytest.raises(ScannerUniverseUnavailableError) as excinfo:
        engine.run(
            ScannerDefinition(
                universe=[],
                conditions=[
                    Condition(name="close", params={}, operator=">", threshold=_FLOOR)
                ],
            )
        )
    assert "universe" in str(excinfo.value)


def test_a_non_strict_scan_of_an_empty_universe_still_returns_nothing() -> None:
    """Replay stays a function of the bars fed.

    **Passed before the fix and must pass after it.** The replay/backtest
    wiring runs unanchored and degrades to an empty result rather than
    refusing; ``strategy/tests/test_strategy_scanner.py`` pins the
    same statement for an empty universe.  Guard, not proof.
    """
    engine = _engine(_lake(["RELIANCE"]), strict=False)
    assert engine.run(ScannerDefinition(universe=[], conditions=[])) == []
