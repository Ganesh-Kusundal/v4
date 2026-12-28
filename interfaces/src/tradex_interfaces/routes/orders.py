"""``/orders`` — submit, list, modify, cancel orders against the bound session.

Route layer responsibility: parse HTTP input → call application handler → map to HTTP.
Business rules (broker capability, engine dispatch) live in tradex_application.orders.
Auth dependencies are preserved unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from tradex_application.orders import (
    BrokerCapabilityError,
    build_modify_request,
    build_order_request,
    lookup_order,
    parse_product,
)
from tradex_application.orders import (
    build_bracket_request as app_build_bracket_request,
)
from tradex_application.orders import (
    cancel_order as app_cancel_order,
)
from tradex_application.orders import (
    modify_order as app_modify_order,
)
from tradex_application.orders import (
    submit_bracket_order as app_submit_bracket_order,
)
from tradex_application.orders import (
    submit_order as app_submit_order,
)
from tradex_domain.constants import (
    BROKER_UNAVAILABLE_MESSAGE,
    DEFAULT_LIMIT,
    IDEMPOTENCY_IN_FLIGHT,
    IDEMPOTENCY_KEY_HEADER,
    IDEMPOTENCY_KEY_REQUIRED_MESSAGE,
    IDEMPOTENCY_KEY_TOO_LONG_MESSAGE,
    MISSING_REQUIRED_FIELD_MESSAGE,
    NO_SESSION_BOUND,
    ORDER_NOT_FOUND_MESSAGE,
    ORDERS_DISABLED_DURING_REPLAY_MESSAGE,
    UNKNOWN_SYMBOL_MESSAGE,
)
from tradex_domain.enums import ProductType
from tradex_domain.execution import OrderReceipt
from tradex_domain.value_objects import CorrelationId, OrderId
from tradex_execution.engine import (
    IdempotencyInflight,
    IdempotencyKeyReuseMismatch,
)

from tradex_interfaces._helpers import engine_order_gate
from tradex_interfaces.contracts import (
    BracketOrderRequestDto,
    OrderUpdateRequest,
    PlaceOrderRequest,
)
from tradex_interfaces.models import OrderResponse
from tradex_interfaces.routes.chart import chart_order_status
from tradex_interfaces.routes.deps import get_session, require_session

log = logging.getLogger(__name__)

_base_router = APIRouter()

#: Wire product strings (what the shell's MIS/CNC/NRML selector sends) ->
#: domain ``ProductType``. Explicit and closed on purpose: the product drives
#: margin treatment, so an unrecognised value must never fall back to the
#: ``INTRADAY`` default. ``COVER_ORDER`` has no wire form and is intentionally
#: absent — no client may request it through this endpoint.
_PRODUCT_BY_WIRE: dict[str, ProductType] = {
    "MIS": ProductType.INTRADAY,
    "CNC": ProductType.DELIVERY,
    "NRML": ProductType.MARGIN,
    "MTF": ProductType.MTF,
}


def _parse_product(body: Any) -> ProductType:
    """HTTP wrapper over the application parser: unknown product -> 422."""
    try:
        return parse_product(body.get("product"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _map_receipt(receipt: OrderReceipt) -> Any:
    """Map an engine ``OrderReceipt`` → ``OrderResponse`` (or a 422 envelope).

    ``submit()`` returns one type for a first submission and for an
    idempotency replay (the recorded receipt); an in-flight reservation is
    surfaced as 409 before reaching this helper.

    A REJECTED receipt is HTTP 422 with the typed error envelope (W1E T6;
    replaces the Node BFF's old 2xx+REJECTED classification). The order
    fields ride beside the envelope so existing BFF-shaped consumers keep
    reading ``order_id``/``status``/``message`` from the same body.
    """
    if receipt.message == IDEMPOTENCY_IN_FLIGHT:
        raise HTTPException(status_code=409, detail="idempotency key is being processed")
    status = chart_order_status(receipt.status)
    if status == "rejected":
        return JSONResponse(
            status_code=422,
            content={
                "error": {"code": "order_rejected", "message": receipt.message},
                "order_id": receipt.order_id.value,
                "status": status,
                "message": receipt.message,
            },
        )
    return OrderResponse(
        order_id=receipt.order_id.value,
        status=status,
        message=receipt.message,
    )



def _resolve_modify_instrument(broker: Any, symbol: Any) -> Any:
    """Resolve a modify's ``symbol`` to exactly one instrument, or reject.

    ``broker.search`` returns every row whose symbol resembles the query —
    including a different exchange's listing of the same symbol. Picking the
    first hit (the old behaviour) silently modifies against whichever
    security the vendor listed first. The modify must name exactly one
    instrument by exact symbol, or it is refused (422) and nothing is sent.
    """
    wanted = str(symbol).strip().upper()
    hits = list(broker.search(symbol))
    exact = [
        hit
        for hit in hits
        if str(getattr(hit, "symbol", "")).strip().upper() == wanted
    ]
    if len(exact) == 1:
        return exact[0]
    if not hits or not exact:
        raise HTTPException(status_code=422, detail=UNKNOWN_SYMBOL_MESSAGE)
    ids = ", ".join(
        str(getattr(hit, "instrument_id", getattr(hit, "symbol", "?"))) for hit in exact
    )
    raise HTTPException(
        status_code=422,
        detail=f"ambiguous symbol {wanted!r}: matches {len(exact)} instruments ({ids}); "
        "refusing to guess",
    )


def _require_idempotency_key(value: str | None) -> CorrelationId:
    """Validate the server-owned mutation idempotency key."""
    if value is None or not value.strip():
        raise HTTPException(
            status_code=422,
            detail=IDEMPOTENCY_KEY_REQUIRED_MESSAGE,
        )
    if len(value.strip()) > 255:
        raise HTTPException(status_code=422, detail=IDEMPOTENCY_KEY_TOO_LONG_MESSAGE)
    return CorrelationId(value=value.strip())


def _require_trading_mode(session: Any) -> None:
    """Reject order mutations on a replay *session*.

    W3D T5: the process-wide replay guard is gone — a replay *run* lives in
    its own run scope (``ReplayController``/``ReplayRun``) and never blocks
    the bound live/paper session (gate:
    ``test_replay_does_not_block_live_orders``). A session whose own mode is
    replay still refuses mutations here; that check is retained despite the
    brief's below-root-read removal note — see the W3D-T567 report (INT to
    rule; ``test_replay_order_gate.py`` pins this contract).
    """
    mode = str(getattr(session, "mode", "")).strip().lower()
    if mode == "replay":
        raise HTTPException(
            status_code=422,
            detail=ORDERS_DISABLED_DURING_REPLAY_MESSAGE,
        )


def _live_orders_enabled(request: Request | None, session: Any) -> bool:
    """Legacy live-orders flag AND the engine gate (W1E T11, fail closed).

    The engine's ``orders_allowed()`` (W1A) is the one gate: when it denies,
    raises, or is missing, this returns ``False`` regardless of what the
    legacy app/config/session flags say. The engine pipeline still enforces
    its own gates on submit either way.
    """
    app = getattr(request, "app", None) if request is not None else None
    state = getattr(app, "state", None) if app is not None else None
    legacy: bool | None = None
    if state is not None:
        if hasattr(state, "live_orders_enabled"):
            legacy = bool(state.live_orders_enabled)
        else:
            cfg = getattr(state, "config", None)
            if cfg is not None and hasattr(cfg, "live_orders_enabled"):
                legacy = bool(cfg.live_orders_enabled)
    if legacy is None:
        legacy = bool(
            getattr(session, "_live_orders_enabled", getattr(session, "live_orders_enabled", True))
        )
    gate = engine_order_gate(session)
    if gate is None or not gate[0]:
        return False
    return legacy


@_base_router.get(
    "/api/orders", response_model=list[OrderResponse]
)
async def list_orders(
    status: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    session: Any | None = Depends(get_session),
) -> list[OrderResponse]:
    if session is None:
        return []
    orders = session.engine.all_orders()
    result = [
        OrderResponse(order_id=str(o.order_id), status=chart_order_status(o.status))
        for o in orders
    ]
    if status is not None:
        result = [o for o in result if o.status.lower() == status.lower()]
    return result[offset : offset + limit]


@_base_router.get(
    "/api/orders/{order_id}", response_model=OrderResponse
)
async def get_order(
    order_id: str,
    session: Any = Depends(require_session(404)),
) -> OrderResponse:
    try:
        oid = order_id if isinstance(order_id, OrderId) else OrderId(value=str(order_id))
        order = await asyncio.to_thread(lookup_order, session.engine, session.broker, oid)
        return OrderResponse(order_id=str(order.order_id), status=chart_order_status(order.status))
    except Exception as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


async def _paper_priced(session: Any, order_request: Any) -> Any:
    """Price a manual paper order at the instrument's last real price.

    A served paper session has no feed, and the simulated fill takes the
    order's own price as the market: "buy at 50" filled at 50 on a stock
    trading at 1,280. With a reference the order fills there, and a limit the
    market has not reached is refused — nothing would ever fill it.
    """
    from dataclasses import replace

    from tradex_brokers.paper.adapter import PaperBroker
    from tradex_domain.enums import OrderSide, OrderType
    from tradex_domain.value_objects import Price

    broker = getattr(session, "broker", None)
    if not isinstance(broker, PaperBroker) or broker.reference_price is None:
        return order_request
    if order_request.order_type not in (OrderType.MARKET, OrderType.LIMIT):
        return order_request
    # A served reference is a broker REST call: never on the event loop.
    reference = await asyncio.to_thread(broker.reference_price, order_request.instrument)
    if reference is None:
        raise ValueError(
            f"paper has no stored price for {order_request.instrument.instrument_id}"
        )
    last = reference[0]
    limit = order_request.price
    if order_request.order_type == OrderType.LIMIT and limit is not None:
        buying = order_request.side == OrderSide.BUY
        if (limit.value < last) if buying else (limit.value > last):
            raise ValueError(
                f"limit {limit.value} is {'below' if buying else 'above'} the last "
                f"price {last}; paper mode has no live feed, so it would never fill"
            )
    return replace(order_request, price=Price(value=last))


async def place_order(
    body: PlaceOrderRequest,
    session: Any | None = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    request: Request = cast(Request, None),
) -> OrderResponse:
    payload = body.model_dump()
    correlation_id = _require_idempotency_key(idempotency_key)
    _require_trading_mode(session)
    if session is None:
        raise HTTPException(status_code=503, detail=NO_SESSION_BOUND)
    is_live = str(getattr(session, "mode", "")).strip().lower() == "live"
    if is_live and not _live_orders_enabled(request, session):
        raise HTTPException(status_code=503, detail="live_orders_disabled")
    try:
        order_request = await _paper_priced(
            session, build_order_request(payload, correlation_id)
        )
        # Venue calls are synchronous and can block for seconds: keep them
        # off the event loop so /api/stream and other routes stay live.
        receipt = await asyncio.to_thread(app_submit_order, session.engine, order_request)
        return _map_receipt(receipt)
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(
            status_code=422, detail=f"{MISSING_REQUIRED_FIELD_MESSAGE}: {exc}"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyKeyReuseMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyInflight as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        log.exception("order submission failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


async def place_bracket_order(
    body: BracketOrderRequestDto,
    session: Any | None = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    request: Request = cast(Request, None),
) -> OrderResponse:
    payload = body.model_dump()
    """Place a bracket (super) order — entry + protective stop/target legs.

    Capability-gated like ``/orders`` is session-bound; the submission itself
    goes through the ``ExecutionEngine`` pipeline (idempotency → risk → fill
    → OMS) as a composite ``BracketOrderRequest`` — brackets are NOT exempt
    from dedup and risk checks. The live fill source forwards the composite
    to the broker's super-order endpoint; an unsupported broker returns 422
    before the engine is reached.
    """
    correlation_id = _require_idempotency_key(idempotency_key)
    _require_trading_mode(session)
    if session is None:
        raise HTTPException(status_code=503, detail=NO_SESSION_BOUND)
    is_live = str(getattr(session, "mode", "")).strip().lower() == "live"
    if is_live and not _live_orders_enabled(request, session):
        raise HTTPException(status_code=503, detail="live_orders_disabled")
    broker = getattr(session, "_broker", None) or getattr(session, "broker", None)
    if broker is None:
        raise HTTPException(status_code=503, detail=BROKER_UNAVAILABLE_MESSAGE)
    try:
        order_request = await _paper_priced(
            session, app_build_bracket_request(payload, correlation_id)
        )
        receipt = await asyncio.to_thread(
            app_submit_bracket_order, session.engine, broker, order_request
        )
        return _map_receipt(receipt)
    except BrokerCapabilityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        raise
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyKeyReuseMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyInflight as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        log.exception("bracket order submission failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


async def modify_order(
    order_id: str,
    body: OrderUpdateRequest,
    session: Any | None = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    request: Request = cast(Request, None),
) -> OrderResponse:
    payload = body.model_dump()
    correlation_id = _require_idempotency_key(idempotency_key)
    _require_trading_mode(session)
    if session is None:
        raise HTTPException(status_code=400, detail=NO_SESSION_BOUND)
    try:
        oid = order_id if isinstance(order_id, OrderId) else OrderId(value=str(order_id))
        correlation_id = _require_idempotency_key(idempotency_key)
        existing = session.engine.get_order(oid)
        if existing is None:
            raise HTTPException(status_code=422, detail=ORDER_NOT_FOUND_MESSAGE)

        symbol = payload.get("symbol")
        if symbol is not None:
            instrument = await asyncio.to_thread(
                _resolve_modify_instrument, session.broker, symbol
            )
        else:
            instrument = existing.instrument

        try:
            order_request = build_modify_request(existing, payload, instrument, correlation_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        order = await asyncio.to_thread(app_modify_order, session.engine, oid, order_request)
        return OrderResponse(order_id=str(order.order_id), status=chart_order_status(order.status))
    except HTTPException:
        raise
    except IdempotencyKeyReuseMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyInflight as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=422, detail=f"{MISSING_REQUIRED_FIELD_MESSAGE}: {exc}"
        ) from exc
    except IndexError as exc:
        raise HTTPException(status_code=422, detail=UNKNOWN_SYMBOL_MESSAGE) from exc
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


async def cancel_order(
    order_id: str,
    session: Any | None = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    request: Request = cast(Request, None),
) -> OrderResponse:

    # Idempotency-Key is mandatory for mutations; the cancel's own key is
    # reserved/replayed by the engine (N2), not just validated here.
    correlation_id = _require_idempotency_key(idempotency_key)
    # Cancel only reduces risk; a replay *run* never blocks it (T5), a
    # replay *session* still does.
    _require_trading_mode(session)
    if session is None:
        raise HTTPException(status_code=400, detail=NO_SESSION_BOUND)
    try:
        oid = order_id if isinstance(order_id, OrderId) else OrderId(value=str(order_id))
        order = await asyncio.to_thread(app_cancel_order, session.engine, oid, correlation_id)
        return OrderResponse(order_id=str(order.order_id), status=chart_order_status(order.status))
    except HTTPException:
        raise
    except IdempotencyKeyReuseMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyInflight as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _make_audit_dep(action: str):
    """Return a FastAPI dependency that emits a structured audit log line.

    Called once per mutation route; the action string is fixed at bind time
    so the log entry always identifies the exact money command.
    """

    def _audit(request: Request) -> None:
        identity = f"ip:{request.client.host if request.client else 'unknown'}"
        log.info(
            "audit.order action=%s identity=%s path=%s",
            action,
            identity,
            request.url.path,
        )

    return _audit


def create_orders_router() -> APIRouter:
    app_router = APIRouter()
    app_router.include_router(_base_router)
    # W3D T6 day-state/run-status queries ride this router until INT
    # registers run_queries.router directly in fastapi_app (handoff list).
    from tradex_interfaces.routes.run_queries import router as _run_queries_router

    app_router.include_router(_run_queries_router)

    # Mutation dependencies for every state-changing order route:
    #   _make_audit_dep    #   3. _make_audit_dep     — structured audit log with caller identity
    def _mut_deps(action: str) -> list:
        return [
            Depends(_make_audit_dep(action)),
        ]

    app_router.add_api_route(
        "/api/orders",
        place_order,
        methods=["POST"],
        response_model=OrderResponse,
        dependencies=_mut_deps("place_order"),
    )
    app_router.add_api_route(
        "/api/orders/bracket",
        place_bracket_order,
        methods=["POST"],
        response_model=OrderResponse,
        dependencies=_mut_deps("place_bracket_order"),
    )
    app_router.add_api_route(
        "/api/orders/{order_id}",
        modify_order,
        methods=["PUT"],
        response_model=OrderResponse,
        dependencies=_mut_deps("modify_order"),
    )
    app_router.add_api_route(
        "/api/orders/{order_id}",
        cancel_order,
        methods=["DELETE"],
        response_model=OrderResponse,
        dependencies=_mut_deps("cancel_order"),
    )
    return app_router


router = create_orders_router()


__all__ = ["create_orders_router", "router"]
