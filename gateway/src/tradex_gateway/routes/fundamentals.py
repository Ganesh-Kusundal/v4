"""``/v1/fundamentals`` — per-instrument reference data + batch.

The service (:mod:`tradex_gateway.fundamentals`) always returns a list of
payloads and raises per request; the wire contract lives here. GET unwraps
``items[0]`` and lets service errors propagate to the app's ``GatewayError``
envelope handler (404 unknown, 422 unsupported field, 503 cold). The batch
route degrades per id — design §5: "only the failing item carries
``{"error": {...}}``; siblings succeed with HTTP 200" — so it calls the
service once per instrument and shapes each ``GatewayError`` into an
``{"instrument", "error"}`` item, keeping the service's list semantics intact.

``derive`` is passed unconditionally (``svc._derive_ltp``): spec §5 shows the
``derived`` block as part of the response, and with no QuoteService wired the
service returns it as null-arms (``market_cap=None, free_float_pct=None``).
Routes never mutate the service (no ``svc._quotes =`` assignment); wiring owns
that, Task 10.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from tradex_gateway.errors import BadRequest, FundamentalsUnavailable, GatewayError
from tradex_gateway.fundamentals import FundamentalsService

router = APIRouter()

#: Positional arg tuple handed to ``app.state.run`` (= ``routes.deps._run``).
_Call = Callable[[list[str], list[str] | None, str | None, bool], list[dict[str, Any]]]


class _BatchBody(BaseModel):
    instruments: list[str]
    source: str | None = None
    fields: str | None = None


@router.get("/v1/fundamentals/{instrument_id}")
async def fundamentals(
    request: Request,
    instrument_id: str,
    fields: str = "",
    source: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    svc = _service(request)
    items = await request.app.state.run(
        _single(svc),
        [instrument_id],
        _field_subset(fields),
        _normalize_source(source),
        bool(refresh),
    )
    return items[0]


@router.post("/v1/fundamentals/batch")
async def fundamentals_batch(request: Request, body: _BatchBody) -> dict[str, Any]:
    svc = _service(request)
    items = await request.app.state.run(
        _batch(svc),
        body.instruments,
        _field_subset(body.fields),
        _normalize_source(body.source),
        False,
    )
    return {"items": items}


def _service(request: Request) -> FundamentalsService:
    """The mounted service, or 503: ``app.state.fundamentals`` is None when FUND_ENABLED=false."""
    svc = getattr(request.app.state, "fundamentals", None)
    if svc is None:
        raise FundamentalsUnavailable("fundamentals disabled")
    return svc


def _field_subset(fields: str | None) -> list[str] | None:
    subset = [part.strip() for part in (fields or "").split(",") if part.strip()]
    return subset or None


def _normalize_source(source: str | None) -> str | None:
    """``strip().lower()``, blank → None; the service matches ``auto`` exactly."""
    return (source or "").strip().lower() or None


def _single(svc: FundamentalsService) -> _Call:
    def call(
        ids: list[str], fields: list[str] | None, source: str | None, refresh: bool
    ) -> list[dict[str, Any]]:
        return svc.fundamentals(
            ids, fields=fields, source=source, refresh=refresh, derive=svc._derive_ltp
        )

    return call


def _batch(svc: FundamentalsService) -> _Call:
    """Per-id service calls so one bad instrument cannot sink its siblings.

    The batch-max guard lives in the service on the *whole* list; calling
    per-id would never trip it, so the route mirrors the check against the
    total here (reading ``svc._config`` — a deliberate route-level copy). The
    field set goes through the service's own :meth:`resolve_fields` for the same
    reason: it is request-level, so it is validated once, up front, rather than
    once per instrument.
    """

    def call(
        ids: list[str], fields: list[str] | None, source: str | None, refresh: bool
    ) -> list[dict[str, Any]]:
        if not ids:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(ids) > svc._config.batch_max:
            raise BadRequest(f"at most {svc._config.batch_max} instruments per request")
        # Request-level state fails the request: validating ``fields`` inside the loop
        # below would answer 200 with one identical unsupported_field item per
        # instrument. Letting the GatewayError propagate gives a single 422 envelope.
        svc.resolve_fields(fields)
        items: list[dict[str, Any]] = []
        for raw in ids:
            try:
                items.append(
                    svc.fundamentals(
                        [raw],
                        fields=fields,
                        source=source,
                        refresh=refresh,
                        derive=svc._derive_ltp,
                    )[0]
                )
            except GatewayError as exc:
                items.append({"instrument": raw, "error": exc.to_envelope()["error"]})
        return items

    return call


__all__ = ["router"]
