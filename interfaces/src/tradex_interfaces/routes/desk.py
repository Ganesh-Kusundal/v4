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
from tradex_application.desk.candidate import ExistingCandidate, assemble_candidate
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
from tradex_application.desk.types import (
    Attestations,
    Candidate,
    CandidateStatus,
    MarketEvidence,
)
from tradex_application.desk.workspace import (
    CATALYST_TYPES,
    ChasingNotConfirmedError,
    DeskState,
    HeatmapSector,
    HydratableCandidate,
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
    DeskImportRequest,
    DeskProposeRequest,
    DeskRefreshRequest,
    DeskStatePutRequest,
    DeskWorkspaceResponse,
    GateResultResponse,
    HeatmapSyncRequest,
    HeatmapSyncResponse,
    ProposalResponse,
    SelectionLogEntry,
    SelectionLogResponse,
)
from tradex_interfaces.desk_evidence import SOURCE_NAMES, gather_inputs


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


_LOCKED_PLAN = (CandidateStatus.FINAL_WATCHLIST, CandidateStatus.ACTIVE_TRADE)


def _clean_symbol(raw: str) -> str:
    s = raw.strip().upper().removeprefix("NSE:")
    for suffix in (".NS", ".BO"):
        s = s.removesuffix(suffix)
    return s


def _evidence_wire(a: Any, failed: tuple[str, ...] | list[str]) -> dict[str, Any]:
    return {
        "name": a.name,
        "session_day": a.session_day,
        "gap_pct": a.gap_pct,
        "nifty_change_pct": a.nifty_change_pct,
        "near_52week_extreme": a.near_52week_extreme,
        "metrics": dataclasses.asdict(a.metrics) if a.metrics is not None else None,
        "news_headlines": [dataclasses.asdict(h) for h in a.news_headlines],
        "restriction_source": a.restriction_source,
        "failed_sources": list(failed),
    }


def _existing_of(rec: HydratableCandidate | None) -> ExistingCandidate | None:
    c = rec.candidate if rec is not None else None
    if c is None:
        return None
    return ExistingCandidate(
        chasing_confirmed=c.chasing_confirmed, total_capital=c.total_capital,
        max_risk_pct=c.max_risk_pct, planned_stop_loss=c.planned_stop_loss,
        planned_target=c.planned_target, side=c.side, product_mode=c.product_mode,
        key_levels_note=c.key_levels_note,
    )


def _merge(
    rec: HydratableCandidate | None,
    symbol: str,
    a: Any,
    failed: list[str],
    req: DeskImportRequest | None,
) -> HydratableCandidate:
    cand = a.candidate
    if rec is not None and rec.status in _LOCKED_PLAN and rec.candidate is not None:
        cand = dataclasses.replace(cand, planned_entry=rec.candidate.planned_entry)
    measured = {
        "candidate": cand, "market": a.market, "current_price": a.current_price,
        "day_change_pct": a.day_change_pct, "evidence": _evidence_wire(a, failed),
    }
    if rec is not None:
        # The user's plan inputs as of now (an edit may have landed while gathering).
        c = rec.candidate
        if c is not None:
            measured["candidate"] = dataclasses.replace(
                cand, chasing_confirmed=c.chasing_confirmed, total_capital=c.total_capital,
                max_risk_pct=c.max_risk_pct, planned_stop_loss=c.planned_stop_loss,
                planned_target=c.planned_target, side=c.side, product_mode=c.product_mode,
                key_levels_note=c.key_levels_note,
            )
        return dataclasses.replace(rec, **measured)
    ct = req.catalyst_type if req and req.catalyst_type in CATALYST_TYPES else None
    return HydratableCandidate(
        id=symbol, symbol=symbol, sector=req.sector if req and req.sector else a.sector,
        status=CandidateStatus.RAW, source=req.source if req else "",
        attest=Attestations(
            catalyst_type=None if ct == "None" else ct,
            catalyst_description=(req.catalyst_description if req else None) or "",
        ),
        **measured,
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

    def _respond(b: DeskBinding, state: DeskState, rev: int, **extra: Any) -> DeskWorkspaceResponse:
        """The hydrated workspace, with any status change since the last one logged."""
        hydrated = hydrate_workspace(state, b.limits)
        log = getattr(b, "selection_log", None)
        if log is not None:
            log.record(
                {h.record.symbol: h.record.status for h in hydrated.candidates},
                datetime.combine(today(), datetime.now(IST).time()),
            )
        return workspace_response(hydrated, rev, **extra)

    @router.get("/selection-log", response_model=SelectionLogResponse)
    async def selection_log(day: str | None = None) -> SelectionLogResponse:
        log = getattr(_binding(), "selection_log", None)
        wanted = day or today().isoformat()
        entries = log.day(wanted) if log is not None else []
        return SelectionLogResponse(day=wanted, entries=[SelectionLogEntry(**e) for e in entries])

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
            # Venue submit is synchronous and can block for seconds — keep it
            # off the event loop so /ws/stream and other routes stay live.
            receipt = await asyncio.to_thread(_desk().confirm, proposal_id)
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
        # Venue cancel is synchronous and can block for seconds — the same
        # surface confirm wraps in to_thread one route above: keep it off the
        # event loop so /ws/stream and the other routes stay live (M7).
        result = await asyncio.to_thread(
            _desk().cancel, order_id, idempotency_key=body.idempotency_key
        )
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
        return _respond(b, state, rev)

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
        return _respond(b, state, rev)

    async def _measure_and_merge(
        symbols: list[str], req: DeskImportRequest | None
    ) -> DeskWorkspaceResponse:
        b = _binding()
        if evidence is None:
            raise HTTPException(status_code=503, detail="desk evidence not bound")
        async with b.lock:
            snapshot, _ = _rolled(b)
        stored = {r.id: r for r in snapshot.candidates}
        now = datetime.combine(today(), datetime.now(IST).time())
        gate = asyncio.Semaphore(8)

        def work(symbol: str) -> tuple[Any, list[str]]:
            rec = stored.get(symbol)
            inputs, failed = gather_inputs(
                symbol, evidence, now_ist=now,
                sector=(req.sector if req else None) or (rec.sector if rec else None),
                existing=_existing_of(rec),
                catalyst_type=req.catalyst_type if req and req.catalyst_type in CATALYST_TYPES
                and req.catalyst_type != "None" else None,
                orb_minutes=req.orb_minutes if req else 15,
            )
            # nifty_bars is the shared index fetch: it succeeds for any typo'd symbol
            if set(failed) >= set(SOURCE_NAMES) - {"nifty_bars"}:
                return None, list(failed)
            try:
                return assemble_candidate(inputs, b.limits), list(failed)
            except ValueError:
                return None, ["assemble"]

        async def one(symbol: str) -> tuple[str, Any, list[str]]:
            async with gate:
                a, failed = await asyncio.to_thread(work, symbol)
            return symbol, a, failed

        results = await asyncio.gather(*(one(s) for s in symbols))
        errors: dict[str, list[str]] = {}
        async with b.lock:
            state, rev = _rolled(b)
            current = {r.id: r for r in state.candidates}
            added = False
            for symbol, a, failed in results:
                if failed:
                    errors[symbol] = failed
                if a is None:
                    continue
                rec = current.get(symbol)
                if rec is None and req is None:
                    continue  # refresh never adds
                added = added or rec is None
                current[symbol] = _merge(rec, symbol, a, failed, req)
            state = dataclasses.replace(state, candidates=tuple(current.values()))
            rev = b.set(state, bump=added)
        return _respond(b, state, rev, import_errors=errors)

    @router.post("/candidates/import", response_model=DeskWorkspaceResponse)
    async def import_candidates(body: DeskImportRequest) -> DeskWorkspaceResponse:
        symbols = list(dict.fromkeys(s for s in map(_clean_symbol, body.symbols) if s))
        return await _measure_and_merge(symbols, body)

    @router.post("/candidates/refresh", response_model=DeskWorkspaceResponse)
    async def refresh_candidates(body: DeskRefreshRequest) -> DeskWorkspaceResponse:
        b = _binding()
        async with b.lock:
            state, _ = _rolled(b)
        ids = [r.id for r in state.candidates]
        if body.ids is not None:
            want = {_clean_symbol(i) for i in body.ids}
            ids = [i for i in ids if i in want]
        return await _measure_and_merge(ids, None)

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
