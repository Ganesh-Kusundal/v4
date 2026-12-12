"""``/desk/*`` — thin routes over ``tradex_application.desk`` (W4A T7, W4B service).

No desk logic lives here: propose/confirm/cancel delegate to ``Desk``
(W4B proposals), evaluate to ``evaluate_gates``, workspace state to
``hydrate_workspace``, and heatmap sync to ``sync_heatmap`` (the T8 heatmap
port consumes the same service). The ``Desk`` instance and the workspace
state provider are bound by INT at registration
(``app.include_router(create_desk_router(desk, state_provider=...))``);
unbound routes answer 503 rather than inventing a desk. The module-level
``router`` is the unbound instance used for schema export.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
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
    DeskState,
    HeatmapSector,
    hydrate_workspace,
    sync_heatmap,
)
from tradex_domain.risk_budget import RiskLimits

from tradex_interfaces.auth.deps import require_auth, require_csrf_if_session
from tradex_interfaces.contracts import (
    DeskCancelRequest,
    DeskCancelResponse,
    DeskConfirmResponse,
    DeskEvaluateRequest,
    DeskProposeRequest,
    DeskWorkspaceResponse,
    GateResultResponse,
    HeatmapSyncRequest,
    HeatmapSyncResponse,
    ProposalResponse,
)

StateProvider = Callable[[], "tuple[DeskState, RiskLimits] | None"]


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
    state_provider: StateProvider | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/desk", tags=["desk"])

    def _desk() -> Desk:
        if desk is None:
            raise HTTPException(status_code=503, detail="desk not bound")
        return desk

    def _state() -> tuple[DeskState, RiskLimits]:
        bound = state_provider() if state_provider is not None else None
        if bound is None:
            raise HTTPException(status_code=503, detail="desk state not bound")
        return bound

    @router.post(
        "/propose",
        dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
        response_model=ProposalResponse,
    )
    async def propose(body: DeskProposeRequest) -> ProposalResponse:
        try:
            return _proposal_wire(_desk().propose(body.candidate_id))
        except ProposalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get(
        "/proposals/{proposal_id}",
        dependencies=[Depends(require_auth)],
        response_model=ProposalResponse,
    )
    async def get_proposal(proposal_id: str) -> ProposalResponse:
        try:
            return _proposal_wire(_desk().get(proposal_id))
        except ProposalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post(
        "/proposals/{proposal_id}/confirm",
        dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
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
        dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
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
        dependencies=[Depends(require_auth)],
        response_model=GateResultResponse,
    )
    async def evaluate(body: DeskEvaluateRequest) -> GateResultResponse:
        candidate = Candidate(**body.candidate.model_dump())
        market = MarketEvidence(**body.market.model_dump())
        return _gate_wire(evaluate_gates(candidate, market))

    @router.get(
        "/state",
        dependencies=[Depends(require_auth)],
        response_model=DeskWorkspaceResponse,
    )
    async def desk_state() -> DeskWorkspaceResponse:
        state, limits = _state()
        hydrated = hydrate_workspace(state, limits)
        wire = dataclasses.asdict(hydrated)
        state_wire = wire.get("state") or {}
        return DeskWorkspaceResponse(
            passing_count=wire.get("passing_count"),
            watchlist_count=wire.get("watchlist_count"),
            is_no_trade_day=wire.get("is_no_trade_day"),
            sectors=list(state_wire.get("sectors") or []),
            candidates=list(wire.get("candidates") or []),
        )

    @router.post(
        "/workspace/heatmap",
        dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
        response_model=HeatmapSyncResponse,
    )
    async def sync_heatmap_route(body: HeatmapSyncRequest) -> HeatmapSyncResponse:
        state, _limits = _state()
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
        synced = sync_heatmap(state, sectors, heatmap_as_of=body.as_of)
        return HeatmapSyncResponse(
            as_of=body.as_of,
            sectors=[dataclasses.asdict(s) for s in synced.sectors],
        )

    return router


router = create_desk_router()
