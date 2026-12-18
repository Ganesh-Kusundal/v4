"""Proposal lifecycle on the journal, confirm recheck, cancel (W4B T2/T3/T5/T6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from tradex_application.desk import Candidate, MarketEvidence
from tradex_application.desk.proposals import (
    ConfirmRejectedError,
    Desk,
    DeskCandidate,
    ProposalExpiredError,
    ProposalState,
    ProposalStateError,
    ProposalUncertainError,
)
from tradex_application.orders import build_bracket_request
from tradex_domain.enums import OrderStatus
from tradex_domain.events import (
    ProposalConfirmed,
    ProposalCreated,
    ProposalExpired,
    ProposalUncertain,
)
from tradex_domain.execution import OrderReceipt
from tradex_domain.value_objects import OrderId

T0 = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)


class Journal:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> int:
        self.events.append(event)
        return len(self.events)

    def replay(self, stream: str = "orders"):
        return iter(self.events)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> datetime:
        return self.t


@dataclass
class Engine:
    raises: Exception | None = None
    submitted: list = field(default_factory=list)

    def submit(self, request):
        if self.raises:
            raise self.raises
        self.submitted.append(request)
        return OrderReceipt(order_id=OrderId(value="O1"), status=OrderStatus.SUBMITTED)

    def cancel(self, order_id, *, correlation_id):
        return SimpleNamespace(status=OrderStatus.CANCELLED, order_id=order_id)


BROKER = SimpleNamespace(capabilities=SimpleNamespace(supports_super_order=True))


def _request():
    return build_bracket_request(
        {
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "side": "BUY",
            "quantity": 10,
            "price": "500",
            "stop_loss_price": "490",
            "target_price": "520",
            "order_type": "LIMIT",
        }
    )


def _market(price: float = 500.0, **kw) -> MarketEvidence:
    base = dict(
        price=price,
        day_change_pct=1.0,
        avg_daily_volume=5_000_000,
        bid_price=price - 0.05,
        ask_price=price + 0.05,
        atr14=7.5,
        beta=1.1,
    )
    return MarketEvidence(**{**base, **kw})


_CAND = Candidate(
    symbol="RELIANCE",
    planned_entry=500,
    planned_stop_loss=490,
    planned_quantity=0,  # no sized plan here: thin-book gate intentionally skipped
    is_circuit_prone=False,
    is_t2t=False,
    is_low_free_float=False,
    corporate_action_verified=True,
    catalyst_type="Sector News",
    is_fresh_news=True,
    vwap_status="Above VWAP (Support Holding)",
    orb_breakout_with_volume=True,
    relative_strength_vs_nifty="Strong Outperformer",
)


def _desk(market: MarketEvidence | None = None, engine: Engine | None = None):
    j, c, e = Journal(), Clock(), engine or Engine()
    state = {"market": market or _market()}
    desk = Desk(
        journal=j,
        clock=c,
        engine=e,
        broker=BROKER,
        source=lambda cid: DeskCandidate(_CAND, state["market"], _request()),
        max_drift_pct=0.5,
    )
    return desk, j, c, e, state


def test_propose_journals_created_and_folds_to_proposed() -> None:
    desk, j, c, _, _ = _desk()
    p = desk.propose("cand_1")
    assert p.state is ProposalState.PROPOSED
    assert p.expires_at == T0 + timedelta(minutes=5)
    assert isinstance(j.events[0], ProposalCreated)
    assert desk.get(p.proposal_id).state is ProposalState.PROPOSED


def test_confirm_submits_through_bracket_path_and_journals() -> None:
    desk, j, _, engine, _ = _desk()
    p = desk.propose("cand_1")
    receipt = desk.confirm(p.proposal_id)
    assert receipt.order_id.value == "O1"
    assert engine.submitted[0].correlation_id.value == p.idempotency_key
    assert isinstance(j.events[-1], ProposalConfirmed)
    assert desk.get(p.proposal_id).state is ProposalState.CONFIRMED


def test_confirm_rejects_on_drift() -> None:
    desk, j, _, engine, state = _desk()
    p = desk.propose("cand_1")
    state["market"] = _market(price=510.0)  # +2% vs 0.5% tolerance
    with pytest.raises(ConfirmRejectedError, match="drift"):
        desk.confirm(p.proposal_id)
    assert engine.submitted == []
    assert desk.get(p.proposal_id).state is ProposalState.PROPOSED


def test_confirm_rejects_when_gates_now_fail() -> None:
    desk, _, _, engine, state = _desk()
    p = desk.propose("cand_1")
    state["market"] = _market(avg_daily_volume=10)
    with pytest.raises(ConfirmRejectedError, match="Gate 1"):
        desk.confirm(p.proposal_id)
    assert engine.submitted == []


def test_proposed_expires_after_five_minutes_and_journals_it() -> None:
    desk, j, c, engine, _ = _desk()
    p = desk.propose("cand_1")
    c.t += timedelta(minutes=5)
    with pytest.raises(ProposalExpiredError):
        desk.confirm(p.proposal_id)
    assert isinstance(j.events[-1], ProposalExpired)
    assert desk.get(p.proposal_id).state is ProposalState.EXPIRED
    assert engine.submitted == []


def test_lost_response_marks_uncertain_and_survives_expiry_then_retry_reuses_key() -> None:
    engine = Engine(raises=TimeoutError("no answer"))
    desk, j, c, _, _ = _desk(engine=engine)
    p = desk.propose("cand_1")
    with pytest.raises(ProposalUncertainError) as ei:
        desk.confirm(p.proposal_id)
    assert ei.value.status == 202
    assert isinstance(j.events[-1], ProposalUncertain)
    c.t += timedelta(hours=1)  # uncertain never expires
    assert desk.get(p.proposal_id).state is ProposalState.UNCERTAIN
    engine.raises = None
    receipt = desk.confirm(p.proposal_id)  # same key, no recheck of drift
    assert receipt.order_id.value == "O1"
    assert engine.submitted[0].correlation_id.value == p.idempotency_key


def test_state_replays_from_a_fresh_desk_over_the_same_journal() -> None:
    desk, j, c, engine, _ = _desk()
    p = desk.propose("cand_1")
    desk.confirm(p.proposal_id)
    fresh = Desk(
        journal=j,
        clock=c,
        engine=engine,
        broker=BROKER,
        source=lambda cid: None,
        max_drift_pct=0.5,
    )
    assert fresh.get(p.proposal_id).state is ProposalState.CONFIRMED


def test_concurrent_confirms_submit_once_and_second_gets_state_error() -> None:
    """Two confirms racing the same proposal: the lock serializes them, the
    loser folds CONFIRMED and gets ProposalStateError — never a 500."""
    import threading

    desk, _, _, engine, _ = _desk()
    p = desk.propose("cand_1")
    outcomes: list = []

    def _go() -> None:
        try:
            outcomes.append(desk.confirm(p.proposal_id))
        except Exception as exc:  # noqa: BLE001 - collecting, not handling
            outcomes.append(exc)

    threads = [threading.Thread(target=_go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    receipts = [o for o in outcomes if not isinstance(o, Exception)]
    errors = [o for o in outcomes if isinstance(o, ProposalStateError)]
    assert len(receipts) == 1
    assert len(errors) == 1
    assert len(engine.submitted) == 1


def test_cancel_goes_through_engine_cancel() -> None:
    desk, *_ = _desk()
    out = desk.cancel("O1", idempotency_key="k1")
    assert out.status is OrderStatus.CANCELLED


def test_desk_has_no_second_bracket_construction_site() -> None:
    import pathlib

    import tradex_application.desk as pkg

    for f in pathlib.Path(pkg.__file__).parent.glob("*.py"):
        assert "BracketOrderRequest(" not in f.read_text(), f.name
