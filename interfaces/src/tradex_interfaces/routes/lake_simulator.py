"""Daily-bar lab routes backed by the W3A backtest driver (W4A T6).

Spec 0007 P2 Task 1 originally ported the TS simulator here; T6 deleted that
economics (``simulate``/``simulate_portfolio`` and their indicator helpers,
pinned by the removed TS-golden parity suites) in favour of the one driver:
``/simulate`` and ``/simulate-portfolio`` load daily bars as before, then run
``BacktestEngine`` via the chart route's strategy factories and payload
mapping. Sanitisation/clamps and the unknown symbol/strategy 400 surface are
unchanged; strategies with no driver factory are a 400, never substituted.
Correlation maths (not trading economics) stays.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from tradex_interfaces.contracts import (
    LakeCorrelationResponse,
    LakeSimulatePortfolioResponse,
    LakeSimulateResponse,
)
from tradex_interfaces.lake import simulator, store

router = APIRouter(prefix="/api/lake", tags=["lake"])


class LakeSimulateRequest(BaseModel):
    symbol: str = "RELIANCE.NS"
    strategy: str = "sma_crossover"
    lookback_days: int = 252
    start_date: str | None = None
    end_date: str | None = None
    initial_capital: float = 100000
    fast_period: int = 15
    slow_period: int = 45
    rsi_oversold: float = 32
    rsi_overbought: float = 68
    bollinger_std: float = 2.0
    position_size_pct: float = 100
    stop_loss_pct: float = 8
    take_profit_pct: float = 0
    commission_bps: float = 5
    slippage_bps: float = 5
    risk_free_rate_pct: float = 6.5


#: Failure classes whose payload keeps its shape but must not ride HTTP 200
#: (W1E T13). A well-formed symbol with no lake bars is a 404; an unservable
#: failure class with no mapping is a 500.
_SIMULATE_FAILURE_STATUS: dict[str, int] = {"lake_unavailable": 404}


def _simulate_response(result: dict[str, Any]) -> Any:
    if result.get("ok") is False:
        status_code = _SIMULATE_FAILURE_STATUS.get(str(result.get("error")), 500)
        return JSONResponse(status_code=status_code, content=result)
    return result


@router.post(
    "/simulate",
    response_model=LakeSimulateResponse,
)
async def lake_simulate(body: LakeSimulateRequest) -> Any:
    return _simulate_response(await asyncio.to_thread(simulator.run_simulate, body))


class LakePortfolioRequest(BaseModel):
    codes: list[str] = []
    days: int = 252
    fast_ma: int = 12
    slow_ma: int = 35
    initial_capital: float = 100000
    fee_rate: float = 0.0005


@router.post(
    "/simulate-portfolio",
    response_model=LakeSimulatePortfolioResponse,
)
async def lake_simulate_portfolio(body: LakePortfolioRequest) -> LakeSimulatePortfolioResponse:
    return LakeSimulatePortfolioResponse.model_validate(
        await asyncio.to_thread(simulator.run_portfolio, body)
    )


class LakeCorrelationRequest(BaseModel):
    codes: list[str] = []
    days: int = 180
    method: str = "pearson"
    include_regime: bool = True


@router.post(
    "/correlation",
    response_model=LakeCorrelationResponse,
)
async def lake_correlation(body: LakeCorrelationRequest) -> LakeCorrelationResponse:
    codes_key = tuple(str(c).strip().upper() for c in body.codes if str(c).strip())
    days = max(30, min(730, int(body.days or 180)))
    method = "spearman" if str(body.method or "pearson").lower() == "spearman" else "pearson"
    include_regime = bool(body.include_regime)
    cache_key = (
        "correlation",
        str(store.ohlcv_base_path()),
        codes_key,
        days,
        method,
        include_regime,
    )
    return LakeCorrelationResponse.model_validate(
        await asyncio.to_thread(
            store.cached_lake_call,
            cache_key,
            lambda: simulator.run_correlation(body),
        )
    )
