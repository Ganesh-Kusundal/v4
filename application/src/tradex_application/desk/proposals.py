"""Order proposals as journal events (port of ``orderProposals.ts`` + confirm).

State is never held in memory: every query folds ``Proposal*`` events from the
journal, so a restart (or a second ``Desk`` over the same journal) sees the same
proposals. ``uncertain`` (lost response) never expires and retries under the
original idempotency key. Submission goes through ``orders.submit_bracket_order``
(the one bracket path); presentation shaping stays in the route layer.
"""

from __future__ import annotations

import enum
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from tradex_domain.events import (
    ProposalConfirmed,
    ProposalCreated,
    ProposalExpired,
    ProposalUncertain,
)
from tradex_domain.execution import BracketOrderRequest, OrderReceipt
from tradex_domain.ports import Clock, JournalPort
from tradex_domain.value_objects import CorrelationId, OrderId

from tradex_application.desk.gates import evaluate_gates
from tradex_application.desk.types import Candidate, MarketEvidence
from tradex_application.orders import cancel_order, submit_bracket_order

PROPOSAL_TTL = timedelta(minutes=5)  # Node route #64
_UNCERTAIN_ERRORS = (TimeoutError, ConnectionError, OSError)


class ProposalState(enum.Enum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class Proposal:
    proposal_id: str
    idempotency_key: str
    request: Any
    expires_at: datetime
    state: ProposalState
    candidate_id: str | None = None
    order_id: str | None = None
    fee_schedule: str = "unverified"


@dataclass(frozen=True, slots=True)
class DeskCandidate:
    """What the desk needs for one candidate id, supplied by the caller (R7)."""

    candidate: Candidate
    market: MarketEvidence
    request: BracketOrderRequest


class ProposalError(Exception):
    pass


class ProposalNotFoundError(ProposalError, KeyError):
    pass


class ProposalExpiredError(ProposalError):
    pass


class ProposalStateError(ProposalError):
    pass


class ConfirmRejectedError(ProposalError):
    """Gates or price no longer hold at confirm time (maps to the typed 422)."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class ProposalUncertainError(ProposalError):
    """Venue outcome unknown: the 202-class receipt. Retry reconciles under the same key."""

    status = 202


class Desk:
    def __init__(
        self,
        *,
        journal: JournalPort,
        clock: Clock,
        engine: Any,
        broker: Any,
        source: Callable[[str], DeskCandidate | None],
        max_drift_pct: float,
    ) -> None:
        self._journal = journal
        self._clock = clock
        self._engine = engine
        self._broker = broker
        self._source = source
        self._max_drift_pct = max_drift_pct  # required: no invented tolerance
        # Confirm folds PROPOSED then submits; two concurrent confirms would
        # both pass the state check and race the engine's idempotency guard.
        # Order submission is rare — one lock for all proposals is fine.
        self._confirm_lock = threading.Lock()

    # -- journal fold -------------------------------------------------------
    def _fold(self) -> dict[str, Proposal]:
        out: dict[str, Proposal] = {}
        for ev in self._journal.replay("orders"):
            if isinstance(ev, ProposalCreated):
                out[ev.proposal_id] = Proposal(
                    ev.proposal_id,
                    ev.idempotency_key,
                    ev.request,
                    ev.expires_at,
                    ProposalState.PROPOSED,
                    ev.candidate_id,
                )
            elif isinstance(ev, (ProposalConfirmed, ProposalExpired, ProposalUncertain)):
                p = out.get(ev.proposal_id)
                if p is None:
                    continue
                if isinstance(ev, ProposalConfirmed):
                    out[p.proposal_id] = replace(
                        p, state=ProposalState.CONFIRMED, order_id=ev.order_id
                    )
                elif isinstance(ev, ProposalExpired):
                    out[p.proposal_id] = replace(p, state=ProposalState.EXPIRED)
                else:
                    out[p.proposal_id] = replace(p, state=ProposalState.UNCERTAIN)
        return out

    def get(self, proposal_id: str) -> Proposal:
        try:
            return self._fold()[proposal_id]
        except KeyError:
            raise ProposalNotFoundError(proposal_id) from None

    # -- operations ---------------------------------------------------------
    def propose(self, candidate_id: str) -> Proposal:
        dc = self._source(candidate_id)
        if dc is None:
            raise ProposalNotFoundError(candidate_id)
        now = self._clock.now()
        pid, key = uuid.uuid4().hex, uuid.uuid4().hex
        self._journal.append(
            ProposalCreated(
                timestamp=now,
                proposal_id=pid,
                idempotency_key=key,
                kind="bracket",
                request=dc.request,
                source="intraday",
                expires_at=now + PROPOSAL_TTL,
                candidate_id=candidate_id,
            )
        )
        return self.get(pid)

    def _recheck(self, p: Proposal) -> None:
        dc = self._source(p.candidate_id) if p.candidate_id else None
        if dc is None:
            return  # chat/plain proposal: nothing to recheck against
        reasons = list(evaluate_gates(dc.candidate, dc.market).auto_reject_reasons)
        entry = float(p.request.price.value)
        drift = abs(dc.market.price - entry) / entry * 100
        if drift > self._max_drift_pct:
            reasons.append(
                f"Price drift {drift:.2f}% exceeds {self._max_drift_pct}% since proposal"
            )
        if reasons:
            raise ConfirmRejectedError(reasons)

    def confirm(self, proposal_id: str) -> OrderReceipt:
        with self._confirm_lock:
            return self._confirm_locked(proposal_id)

    def _confirm_locked(self, proposal_id: str) -> OrderReceipt:
        p = self.get(proposal_id)
        now = self._clock.now()
        if p.state in (ProposalState.CONFIRMED, ProposalState.EXPIRED):
            raise ProposalStateError(f"proposal is {p.state.value}")
        if p.state is ProposalState.PROPOSED:
            if now >= p.expires_at:
                self._journal.append(
                    ProposalExpired(
                        timestamp=now,
                        proposal_id=p.proposal_id,
                        idempotency_key=p.idempotency_key,
                        expires_at=p.expires_at,
                    )
                )
                raise ProposalExpiredError(proposal_id)
            # An uncertain retry skips this: the order may already exist at the venue.
            self._recheck(p)
        request = replace(p.request, correlation_id=CorrelationId(value=p.idempotency_key))
        try:
            result = submit_bracket_order(self._engine, self._broker, request)
        except _UNCERTAIN_ERRORS as exc:
            self._journal.append(
                ProposalUncertain(
                    timestamp=now,
                    proposal_id=p.proposal_id,
                    idempotency_key=p.idempotency_key,
                    detail=str(exc),
                )
            )
            raise ProposalUncertainError(str(exc)) from exc
        receipt = result if isinstance(result, OrderReceipt) else OrderReceipt(order_id=result)
        oid: OrderId = receipt.order_id
        self._journal.append(
            ProposalConfirmed(
                timestamp=now,
                proposal_id=p.proposal_id,
                idempotency_key=p.idempotency_key,
                order_id=oid.value,
                status=receipt.status.value,
            )
        )
        return receipt

    def cancel(self, order_id: str, *, idempotency_key: str) -> Any:
        """Legal in every day state: no OPEN-only check here (R13 is W3C's machine)."""
        return cancel_order(
            self._engine, OrderId(value=order_id), CorrelationId(value=idempotency_key)
        )
