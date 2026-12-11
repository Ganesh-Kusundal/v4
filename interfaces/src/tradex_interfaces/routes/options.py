"""``/options/*`` — thin routes over ``tradex_analytics.options`` (W4A T7, W4C maths).

Payoff, strategy-compare, volatility surface and surface diagnostics
delegate to the merged W4C functions; no maths lives here. (The chain route
already exists as ``GET /option-chain/{underlying}`` in ``market_data.py``,
with broker Greeks; it is not duplicated.) Registration by INT at the 4a
merge: ``app.include_router(options_router)``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from tradex_analytics.options import (
    analyze_options_payoff,
    compare_options_strategies,
    compute_volatility_surface,
    diagnose_volatility_surface,
)

from tradex_interfaces.auth.deps import require_auth
from tradex_interfaces.contracts import (
    OptionsCompareRequest,
    OptionsCompareResponse,
    OptionsPayoffRequest,
    OptionsPayoffResponse,
    VolSurfaceDiagnosticsRequest,
    VolSurfaceDiagnosticsResponse,
    VolSurfaceRequest,
    VolSurfaceResponse,
)

router = APIRouter(prefix="/options", tags=["options"])


def _call(fn: object, **kwargs: object) -> dict:
    try:
        return fn(**kwargs)  # type: ignore[operator]
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/payoff",
    dependencies=[Depends(require_auth)],
    response_model=OptionsPayoffResponse,
)
async def options_payoff(body: OptionsPayoffRequest) -> OptionsPayoffResponse:
    params = body.model_dump(exclude={"legs"})
    result = _call(analyze_options_payoff, legs=body.legs, **params)
    return OptionsPayoffResponse(**result)


@router.post(
    "/strategy-compare",
    dependencies=[Depends(require_auth)],
    response_model=OptionsCompareResponse,
)
async def options_compare(body: OptionsCompareRequest) -> OptionsCompareResponse:
    params = body.model_dump(exclude={"strategies", "baseline_index"})
    result = _call(
        compare_options_strategies,
        strategies=body.strategies,
        baseline_index=body.baseline_index,
        **params,
    )
    return OptionsCompareResponse(**result)


@router.post(
    "/volatility-surface",
    dependencies=[Depends(require_auth)],
    response_model=VolSurfaceResponse,
)
async def volatility_surface(body: VolSurfaceRequest) -> VolSurfaceResponse:
    result = _call(
        compute_volatility_surface,
        observations=body.observations,
        spot=body.spot,
        strikes=body.strikes,
        expiries=body.expiries,
    )
    return VolSurfaceResponse(**result)


@router.post(
    "/volatility-surface/diagnostics",
    dependencies=[Depends(require_auth)],
    response_model=VolSurfaceDiagnosticsResponse,
)
async def volatility_surface_diagnostics(
    body: VolSurfaceDiagnosticsRequest,
) -> VolSurfaceDiagnosticsResponse:
    result = _call(
        diagnose_volatility_surface,
        observations=body.observations,
        spot=body.spot,
        risk_free_rate=body.risk_free_rate,
        dividend_yield=body.dividend_yield,
    )
    return VolSurfaceDiagnosticsResponse(**result)
