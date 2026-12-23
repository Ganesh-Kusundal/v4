"""The fetch deadline must cross the fetcher boundary through a public seam.

`fetch_with_backoff` used to assign `fetcher._deadline` directly. That is a
foreign private write: it silently does nothing for a double that never reads
the attribute, and the deadline was lost in exactly those tests.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from tradex_domain.enums import Timeframe
from tradex_domain.errors import BudgetExhaustedError
from tradex_market_data import parallel_fetcher
from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher, fetch_with_backoff


class _RecordingFetcher:
    def __init__(self) -> None:
        self.deadlines: list[float | None] = []

    def set_deadline(self, deadline: float | None) -> None:
        self.deadlines.append(deadline)

    def fetch(self, instruments, timeframe, start, end, ranges=None):
        return {str(i.instrument_id): object() for i in instruments}, []


def test_fetch_with_backoff_sets_the_deadline_through_the_public_method() -> None:
    fetcher = _RecordingFetcher()
    batch = [SimpleNamespace(instrument_id="NSE:TEST")]
    stamp = datetime(2026, 10, 22, tzinfo=UTC)

    fetch_with_backoff(fetcher, batch, Timeframe.D1, stamp, stamp, deadline=123.5)

    assert fetcher.deadlines == [123.5]


class _BudgetBroker:
    """Refuses the first ``refusals`` history calls for lack of budget."""

    def __init__(self, retry_after: float, refusals: int = 1) -> None:
        self.retry_after = retry_after
        self.refusals = refusals
        self.calls = 0

    def history(self, inst, timeframe, start, end):
        self.calls += 1
        if self.calls <= self.refusals:
            raise BudgetExhaustedError("spent", retry_after=self.retry_after)
        candle = SimpleNamespace(timestamp=start)
        return SimpleNamespace(candles=[candle])


@pytest.fixture
def slept(monkeypatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr(parallel_fetcher.time, "sleep", waits.append)
    return waits


def _fetch(broker: _BudgetBroker, days: int = 1, deadline: float | None = None):
    fetcher = ParallelHistoryFetcher({"upstox": broker})
    fetcher.set_deadline(deadline)
    start = datetime(2026, 8, 1, tzinfo=UTC)
    inst = SimpleNamespace(instrument_id="NSE:RELIANCE")
    return fetcher.fetch([inst], Timeframe.M1, start, start + timedelta(days=days))


# 1 day goes to the broker directly; 45 days are chunked and stitched.
@pytest.mark.parametrize("days", [1, 45])
def test_history_waits_for_the_budget_then_succeeds(
    slept, monkeypatch, caplog, days
) -> None:
    caplog.set_level(logging.INFO, logger=parallel_fetcher.__name__)
    monkeypatch.setattr(
        parallel_fetcher, "HistoricalSeries", lambda **kw: SimpleNamespace(**kw)
    )
    results, errors = _fetch(_BudgetBroker(45.8), days=days)

    assert slept == [45.8]
    assert "NSE:RELIANCE" in results
    assert errors == []
    waits = [m for m in caplog.messages if "NSE:RELIANCE" in m and "45.8" in m]
    assert len(waits) == len(slept)
    assert "spent" not in caplog.text


@pytest.mark.parametrize(
    ("retry_after", "refusals", "deadline_in", "expected"),
    [
        (600.0, 1, None, []),  # one wait longer than the cap
        (45.0, 1, 10.0, []),  # would end past the deadline
        (40.0, 2, None, [40.0]),  # the cap covers the total, not each wait
    ],
)
def test_history_does_not_wait_past_the_deadline_or_the_cap(
    slept, retry_after, refusals, deadline_in, expected
) -> None:
    deadline = None if deadline_in is None else time.monotonic() + deadline_in
    results, errors = _fetch(_BudgetBroker(retry_after, refusals), deadline=deadline)

    assert slept == expected
    assert results == {}
    assert len(errors) == 1
