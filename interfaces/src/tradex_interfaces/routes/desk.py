"""``/desk/*`` — thin routes over ``tradex_application.desk`` (W4A T7, W4B service).

No desk logic lives here: propose/confirm/cancel delegate to ``Desk``
(W4B proposals), evaluate to ``evaluate_gates``, workspace state to
``hydrate_workspace``, and heatmap sync to ``sync_heatmap`` (the T8 heatmap
port consumes the same service). The ``Desk`` instance and the workspace
state provider are bound by INT at registration
(``app.include_router(create_desk_router(desk, binding=...))``);
unbound routes answer 503 rather than inventing a desk. The module-level
``router`` is the unbound instance used for schema export.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Protocol

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from tradex_application.desk.gates import GateResult, evaluate_gates
from tradex_application.desk.proposals import (
    ConfirmRejectedError,
    Desk,
    Proposal,
    ProposalExpiredError,
    ProposalNotFoundError,
    ProposalStateError,
    ProposalUncertainError,
)
from tradex_application.desk.types import Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ChasingNotConfirmedError,
    DeskState,
    HeatmapSector,
    HydratedWorkspace,
    WatchlistCapError,
    apply_intents,
    hydrate_workspace,
    roll_trading_day,
    sync_heatmap,
)
from tradex_application.orders import BrokerCapabilityError
from tradex_domain.market_calendar import IST
from tradex_domain.risk_budget import RiskLimits

from tradex_interfaces.contracts import (
    DeskCancelRequest,
    DeskCancelResponse,
    DeskConfirmResponse,
    DeskEvaluateRequest,
    DeskProposeRequest,
    DeskStatePutRequest,
    DeskWorkspaceResponse,
    GateResultResponse,
    HeatmapSyncRequest,
    HeatmapSyncResponse,
    ProposalResponse,
)


class DeskBinding(Protocol):
    limits: RiskLimits
    lock: asyncio.Lock  # every read-modify-write of desk state holds it

    def get(self) -> tuple[DeskState, int]: ...  # (state, intent_rev)

    def set(self, state: DeskState, *, bump: bool) -> int: ...  # persists; returns intent_rev


def workspace_response(
    hydrated: HydratedWorkspace, revision: int, **extra: Any
) -> DeskWorkspaceResponse:
    wire = dataclasses.asdict(hydrated)
    st = wire.get("state") or {}
    return DeskWorkspaceResponse(
        passing_count=wire.get("passing_count"),
        watchlist_count=wire.get("watchlist_count"),
        is_no_trade_day=wire.get("is_no_trade_day"),
        no_trade_banner=wire.get("no_trade_banner", False),
        sectors=list(st.get("sectors") or []),
        candidates=list(wire.get("candidates") or []),
        revision=revision,
        trading_day=st.get("trading_day"),
        news_events=list(st.get("news_events") or []),
        journal_entries=list(st.get("journal_entries") or []),
        archived_days=list(st.get("archived_days") or []),
        revenge_cooldown_active=bool(st.get("revenge_cooldown_active")),
        last_loss_symbol=st.get("last_loss_symbol"),
        guardrails=list(wire.get("guardrails") or []),
        journal_analytics=wire.get("journal_analytics"),
        **extra,
    )


def _proposal_wire(p: Proposal) -> ProposalResponse:
    return ProposalResponse(
        proposal_id=p.proposal_id,
        candidate_id=p.candidate_id,
        state=p.state.value,
        expires_at=p.expires_at.isoformat(),
        order_id=str(p.order_id.value) if p.order_id is not None else None,
        fee_schedule=p.fee_schedule,
    )


def _gate_wire(result: GateResult) -> GateResultResponse:
    return GateResultResponse(
        liquidity_passed=result.liquidity_passed,
        volatility_passed=result.volatility_passed,
        restrictions_passed=result.restrictions_passed,
        catalyst_passed=result.catalyst_passed,
        technical_passed=result.technical_passed,
        spread=result.spread,
        atr_pct_of_price=result.atr_pct_of_price,
        passed_count=result.passed_count,
        auto_rejected=result.auto_rejected,
        auto_reject_reasons=list(result.auto_reject_reasons),
        warnings=list(result.warnings),
        all_passed=result.all_passed,
        fee_schedule=result.fee_schedule,
    )


def create_desk_router(
    desk: Desk | None = None,
    *,
    binding: DeskBinding | None = None,
    evidence: Any | None = None,
    today: Callable[[], date] = lambda: datetime.now(IST).date(),
) -> APIRouter:
    router = APIRouter(prefix="/api/desk", tags=["desk"])

    def _desk() -> Desk:
        if desk is None:
            raise HTTPException(status_code=503, detail="desk not bound")
        return desk

    def _binding() -> DeskBinding:
        if binding is None:
            raise HTTPException(status_code=503, detail="desk state not bound")
        return binding

    def _rolled(b: DeskBinding) -> tuple[DeskState, int]:
        """Caller holds the lock. Persists the day roll, never hydrated state."""
        state, rev = b.get()
        rolled = roll_trading_day(state, today())
        if rolled is not state:
            return rolled, b.set(rolled, bump=True)
        return state, rev

    @router.post(
        "/propose",
        response_model=ProposalResponse,
    )
    async def propose(body: DeskProposeRequest) -> ProposalResponse:
        try:
            return _proposal_wire(_desk().propose(body.candidate_id))
        except ProposalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get(
        "/proposals/{proposal_id}",
        response_model=ProposalResponse,
    )
    async def get_proposal(proposal_id: str) -> ProposalResponse:
        try:
            return _proposal_wire(_desk().get(proposal_id))
        except ProposalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post(
        "/proposals/{proposal_id}/confirm",
        response_model=DeskConfirmResponse,
    )
    async def confirm_proposal(proposal_id: str) -> Any:
        try:
            receipt = _desk().confirm(proposal_id)
        except ProposalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ProposalExpiredError as exc:
            raise HTTPException(status_code=410, detail="proposal expired") from exc
        except ProposalStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ConfirmRejectedError as exc:
            raise HTTPException(
                status_code=422,
                detail={"message": "confirm rejected", "reasons": exc.reasons},
            ) from exc
        except BrokerCapabilityError as exc:
            # The venue cannot take a bracket order: a client error, as on
            # POST /orders/bracket, not a server fault.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProposalUncertainError as exc:
            # Venue outcome unknown: the 202-class receipt (retry reconciles
            # under the same idempotency key) — mirrors Desk's own contract.
            return JSONResponse(
                status_code=202,
                content={
                    "proposal_id": proposal_id,
                    "status": "uncertain",
                    "detail": str(exc),
                },
            )
        return DeskConfirmResponse(
            order_id=str(receipt.order_id.value),
            status=receipt.status.value,
        )

    @router.post(
        "/orders/{order_id}/cancel",
        response_model=DeskCancelResponse,
    )
    async def cancel_order(
        order_id: str, body: DeskCancelRequest
    ) -> DeskCancelResponse:
        result = _desk().cancel(order_id, idempotency_key=body.idempotency_key)
        status = getattr(result, "status", None)
        return DeskCancelResponse(
            order_id=order_id,
            status=str(getattr(status, "value", status)),
        )

    @router.post(
        "/evaluate",
        response_model=GateResultResponse,
    )
    async def evaluate(body: DeskEvaluateRequest) -> GateResultResponse:
        candidate = Candidate(**body.candidate.model_dump())
        market = MarketEvidence(**body.market.model_dump())
        return _gate_wire(evaluate_gates(candidate, market))

    @router.get(
        "/state",
        response_model=DeskWorkspaceResponse,
    )
    async def desk_state() -> DeskWorkspaceResponse:
        b = _binding()
        async with b.lock:
            state, rev = _rolled(b)
        return workspace_response(hydrate_workspace(state, b.limits), rev)

    @router.put(
        "/state",
        response_model=DeskWorkspaceResponse,
    )
    async def put_desk_state(body: DeskStatePutRequest) -> DeskWorkspaceResponse:
        b = _binding()
        async with b.lock:
            state, rev = _rolled(b)
            if body.revision != rev:
                raise HTTPException(
                    status_code=409, detail={"message": "stale revision", "revision": rev}
                )
            try:
                state = apply_intents(state, body.state)
            except (WatchlistCapError, ChasingNotConfirmedError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            rev = b.set(state, bump=True)
        return workspace_response(hydrate_workspace(state, b.limits), rev)

    @router.post(
        "/workspace/heatmap",
        response_model=HeatmapSyncResponse,
    )
    async def sync_heatmap_route(body: HeatmapSyncRequest) -> HeatmapSyncResponse:
        b = _binding()
        sectors = [
            HeatmapSector(
                sector=str(raw.get("sector", "")),
                index_symbol=raw.get("index_symbol"),
                index_level=raw.get("index_level"),
                change_pct=raw.get("change_pct"),
                status=str(raw.get("status") or "Mixed"),
                source=raw.get("source"),
                liquid_peers=tuple(raw.get("liquid_peers") or ()),
            )
            for raw in body.sectors
        ]
        async with b.lock:
            state, _rev = b.get()
            synced = sync_heatmap(state, sectors, heatmap_as_of=body.as_of)
            b.set(synced, bump=False)
        return HeatmapSyncResponse(
            as_of=body.as_of,
            sectors=[dataclasses.asdict(s) for s in synced.sectors],
        )

    return router


router = create_desk_router()
