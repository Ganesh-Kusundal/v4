"""TradingDayMachine: every edge, every refusal, no undefined state (W3C T1)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from itertools import product

import pytest
from hypothesis import given
from hypothesis import strategies as st
from tradex_domain.enums import DayState
from tradex_domain.events import DayAdvanced, DayTransitionBlocked
from tradex_runtime.day import (
    LEGAL_EDGES,
    DayTransitionBlockedError,
    TradingDayMachine,
    order_allowed,
)

S = DayState
D1, D2 = date(2026, 12, 11), date(2026, 12, 14)
NOW = datetime(2026, 12, 11, 3, 45, tzinfo=UTC)


class _Clock:
    def now(self) -> datetime:
        return NOW


class _Journal:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> int:
        self.events.append(event)
        return len(self.events)


def _machine(state=S.PRE_OPEN, **kw):
    j = _Journal()
    return TradingDayMachine(D1, _Clock(), j, state=state, **kw), j


@pytest.mark.parametrize(("src", "dst"), sorted(LEGAL_EDGES))
def test_every_legal_edge_advances_and_journals(src, dst) -> None:
    m, j = _machine(src)
    ev = m.advance(dst, session_date=D2 if dst is S.PRE_OPEN else None)
    assert isinstance(ev, DayAdvanced)
    assert (ev.from_state, ev.to_state, ev.timestamp) == (src, dst, NOW)
    assert m.state is dst
    assert j.events == [ev]
    assert ev.trading_day == (D2 if dst is S.PRE_OPEN else D1)


def test_legal_edges_are_the_daily_cycle() -> None:
    assert LEGAL_EDGES == {
        (S.PRE_OPEN, S.OPEN), (S.OPEN, S.CLOSING), (S.CLOSING, S.CLOSED),
        (S.CLOSED, S.RECONCILED), (S.RECONCILED, S.PRE_OPEN),
    }  # fmt: skip


@pytest.mark.parametrize(("src", "dst"), [p for p in product(S, S) if p not in LEGAL_EDGES])
def test_every_illegal_edge_raises_with_event_and_holds(src, dst) -> None:
    m, j = _machine(src)
    with pytest.raises(DayTransitionBlockedError) as ei:
        m.advance(dst, session_date=D2)
    ev = ei.value.event
    assert isinstance(ev, DayTransitionBlocked)
    assert (ev.from_state, ev.to_state, ev.timestamp) == (src, dst, NOW)
    assert ev.reason
    assert m.state is src
    assert j.events == [ev]


def test_failed_precondition_blocks_journals_and_holds() -> None:
    m, j = _machine(preconditions={S.OPEN: [lambda: "reconcile failed"]})
    with pytest.raises(DayTransitionBlockedError) as ei:
        m.advance(S.OPEN)
    assert ei.value.event.reason == "reconcile failed"
    assert m.state is S.PRE_OPEN
    assert [type(e) for e in j.events] == [DayTransitionBlocked]


def test_passing_precondition_advances() -> None:
    m, _ = _machine(preconditions={S.OPEN: [lambda: None]})
    assert m.advance(S.OPEN).to_state is S.OPEN


def test_next_day_needs_a_later_session_date() -> None:
    m, _ = _machine(S.RECONCILED)
    for bad in (None, D1):
        with pytest.raises(DayTransitionBlockedError):
            m.advance(S.PRE_OPEN, session_date=bad)
    assert m.state is S.RECONCILED
    m.advance(S.PRE_OPEN, session_date=D2)
    assert m.day.session_date == D2


def test_session_date_on_non_pre_open_advance_is_refused_not_ignored() -> None:
    m, j = _machine()
    with pytest.raises(DayTransitionBlockedError) as ei:
        m.advance(S.OPEN, session_date=D2)
    assert "session_date" in ei.value.event.reason
    assert m.state is S.PRE_OPEN
    assert m.day.session_date == D1
    assert [type(e) for e in j.events] == [DayTransitionBlocked]


def test_failing_journal_append_holds_the_state() -> None:
    class _ExplodingJournal(_Journal):
        def append(self, event):
            raise RuntimeError("journal disk full")

    m = TradingDayMachine(D1, _Clock(), _ExplodingJournal())
    with pytest.raises(RuntimeError, match="journal disk full"):
        m.advance(S.OPEN)
    assert m.state is S.PRE_OPEN


@pytest.mark.parametrize("state", list(S))
def test_exits_and_cancels_legal_in_every_state(state) -> None:
    assert order_allowed(state, risk_increasing=False)
    assert order_allowed(state, risk_increasing=True) is (state is S.OPEN)


@given(st.lists(st.sampled_from(list(S)), max_size=40))
def test_no_sequence_reaches_an_undefined_state(targets) -> None:
    m, j = _machine()
    day = D1
    for t in targets:
        day = date.fromordinal(day.toordinal() + 1)
        try:
            m.advance(t, session_date=day)
        except DayTransitionBlockedError:
            pass
        assert m.state in S
    assert all(
        (e.from_state, e.to_state) in LEGAL_EDGES for e in j.events if isinstance(e, DayAdvanced)
    )
