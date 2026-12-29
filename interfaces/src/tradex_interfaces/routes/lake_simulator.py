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
import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from tradex_domain.instruments import Equity

from tradex_interfaces.contracts import (
    LakeCorrelationResponse,
    LakeSimulatePortfolioResponse,
    LakeSimulateResponse,
)
from tradex_interfaces.routes.lake_query import (
    _cached_lake_call,
    _make_query_service,
    _normalize_lake_symbol,
    _ohlcv_base_path,
)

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


def _load_daily_bars_batch(
    symbols_raw: list[str], limit_days: int, end_date: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Fast partition-pruned daily bar load for multiple symbols in one DuckDB scan."""
    raw_to_lake: dict[str, str] = {}
    valid_lake_syms: list[str] = []
    seen_lake: set[str] = set()
    ohlcv_base = _ohlcv_base_path()
    for raw in symbols_raw:
        lake = _normalize_lake_symbol(raw)
        if not lake or not re.fullmatch(r"[A-Z0-9.\-&]+", lake):
            continue
        if not (ohlcv_base / f"symbol={lake}").is_dir():
            continue
        raw_to_lake[raw] = lake
        if lake not in seen_lake:
            seen_lake.add(lake)
            valid_lake_syms.append(lake)

    if not valid_lake_syms:
        return {raw: [] for raw in symbols_raw}

    from duck_analytics.config import months_between

    months_back = max(3, min(48, int((int(limit_days) * 1.6) / 28) + 2))
    today = date.today()
    first = today.year * 12 + today.month - months_back  # 0-based month index
    months = months_between(date(first // 12, first % 12 + 1, 1), today)
    try:
        cat, svc = _make_query_service(symbols=tuple(valid_lake_syms), months=months)
    except FileNotFoundError:
        return {raw: [] for raw in symbols_raw}
    try:
        where_end = f"AND timestamp::DATE <= DATE '{end_date}'" if end_date else ""
        sql = f"""
        WITH daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                round(first(open ORDER BY timestamp), 4) AS open,
                round(max(high), 4) AS high,
                round(min(low), 4) AS low,
                round(last(close ORDER BY timestamp), 4) AS close,
                round(sum(volume), 2) AS volume,
                row_number() OVER (PARTITION BY symbol ORDER BY timestamp::DATE DESC) AS rn_desc
            FROM ohlcv_raw
            WHERE 1=1 {where_end}
            GROUP BY symbol, dt
        )
        SELECT symbol, dt::VARCHAR AS time, open, high, low, close, volume
        FROM daily
        WHERE rn_desc <= {int(limit_days)}
        ORDER BY symbol ASC, dt ASC
        """
        # The service's hard cap, and an error past it: a silently truncated
        # series would shorten some symbol's history.
        res = svc.execute(sql, limit=50_000, require_complete=True)
        by_lake: dict[str, list[dict[str, Any]]] = {s: [] for s in valid_lake_syms}
        for sym, time_str, o, h, low, c, v in res.rows:
            if o is None or c is None:
                continue
            by_lake.setdefault(str(sym), []).append(
                {
                    "time": str(time_str),
                    "open": float(o),
                    "high": float(h),
                    "low": float(low),
                    "close": float(c),
                    "volume": float(v or 0),
                }
            )
        return {raw: by_lake.get(raw_to_lake.get(raw, ""), []) for raw in symbols_raw}
    finally:
        cat.close()


def _load_daily_bars(
    symbol_raw: str, limit_days: int, end_date: str | None
) -> list[dict[str, Any]]:
    """Daily bars through partition-pruned DuckDB read, falling back to full catalog if older."""
    if not end_date and int(limit_days) <= 900:
        fast = _load_daily_bars_batch([symbol_raw], limit_days, None).get(symbol_raw, [])
        if fast:
            return fast
    sym = _normalize_lake_symbol(symbol_raw)
    if not sym or not re.fullmatch(r"[A-Z0-9.\-&]+", sym):
        return []
    sym_dir = _ohlcv_base_path() / f"symbol={sym}"
    if not sym_dir.is_dir():
        return []
    start_year = max(2020, datetime.now().year - max(1, (limit_days // 220) + 2))
    cat, svc = _make_query_service(symbols=(sym,))
    try:
        where_end = f"AND timestamp::DATE <= DATE '{end_date}'" if end_date else ""
        sql = f"""
        SELECT time, open, high, low, close, volume
        FROM (
            SELECT
                timestamp::DATE::VARCHAR AS time,
                round(first(open ORDER BY timestamp), 4) AS open,
                round(max(high), 4) AS high,
                round(min(low), 4) AS low,
                round(last(close ORDER BY timestamp), 4) AS close,
                round(sum(volume), 2) AS volume,
                timestamp::DATE AS dt
            FROM ohlcv
            WHERE symbol = '{sym}' AND year >= {start_year} {where_end}
            GROUP BY dt
            ORDER BY dt DESC
            LIMIT {int(limit_days)}
        )
        ORDER BY dt ASC
        """
        res = svc.execute(sql, limit=int(limit_days))
        return [
            {
                "time": str(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5] or 0),
            }
            for row in res.rows
            if row[1] is not None and row[4] is not None
        ]
    finally:
        cat.close()


def _daily_candles(bars: list[dict[str, Any]], instrument: Any) -> list[Any]:
    """Lake daily bar dicts -> domain D1 candles for the backtest driver."""
    from tradex_domain.enums import Timeframe
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    candles: list[Any] = []
    for bar in bars:
        day = date.fromisoformat(str(bar["time"])[:10])

        def _price(value: Any) -> Price:
            return Price(Decimal(str(value)))

        candles.append(
            Candle(
                instrument=instrument,
                timeframe=Timeframe.D1,
                ohlc=OHLC(
                    open=_price(bar["open"]),
                    high=_price(bar["high"]),
                    low=_price(bar["low"]),
                    close=_price(bar["close"]),
                ),
                volume=Quantity(Decimal(str(bar.get("volume") or 0))),
                timestamp=datetime(day.year, day.month, day.day),
            )
        )
    return candles


def _simulate_strategy(
    params: dict[str, Any], instrument: Any
) -> tuple[Any, dict[str, Any]]:
    """Lake strategy name -> W3A driver factory (chart ``_build_strategy``).

    Only strategies with a registered driver factory run; anything else is a
    400, never a silent substitution (W1E T12 / W4A T6). Returns the strategy
    plus the driver params actually handed to the factory, so the response's
    ``applied`` block can state what the driver used.
    """
    from tradex_interfaces.routes.chart import _build_strategy

    name = str(params["strategy"])
    if name == "sma_crossover":
        factory, driver_params = "sma_cross", {
            "fast": params["fast_period"],
            "slow": params["slow_period"],
        }
    elif name == "rsi_mean_reversion":
        factory, driver_params = "mean_reversion", {"period": params["fast_period"]}
    else:
        raise SimulateValidationError(f"Unknown strategy: {name!r}")
    try:
        strategy = _build_strategy(factory, instrument, driver_params)
    except HTTPException as exc:
        raise SimulateValidationError(str(exc.detail)) from exc
    return strategy, {"driver": factory, "driver_params": driver_params}


def _align_equity_curves(
    curves: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Inner-join per-symbol equity curves on common timestamps; sum equity."""
    if not curves:
        return []
    by_time = {
        sym: {point["time"]: point["value"] for point in points}
        for sym, points in curves.items()
    }
    common = sorted(set.intersection(*(set(m) for m in by_time.values())))
    out: list[dict[str, Any]] = []
    peak: float | None = None
    for t in common:
        equity = round(sum(m[t] for m in by_time.values()), 2)
        peak = equity if peak is None else max(peak, equity)
        out.append(
            {
                "time": t,
                "equity": equity,
                "drawdown": round((equity - peak) / peak, 5) if peak else 0.0,
            }
        )
    return out


def _run_simulate(body: LakeSimulateRequest) -> dict[str, Any]:
    try:
        params = sanitize_simulate_params(body.model_dump())
    except SimulateValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    warmup = max(params["slow_period"], params["fast_period"], 30) + 10
    if params["start_date"] and params["end_date"]:
        span = (
            date.fromisoformat(params["end_date"]) - date.fromisoformat(params["start_date"])
        ).days
        limit_days = min(4000, span + warmup + 30)
        all_bars = _load_daily_bars(params["symbol"], limit_days, params["end_date"])
        bars = [b for b in all_bars if params["start_date"] <= b["time"] <= params["end_date"]]
        if len(bars) < 5:
            detail = (
                f"Fewer than 5 trading days of price data were found for "
                f"{params['symbol']} between {params['start_date']} and "
                f"{params['end_date']}."
            )
            raise HTTPException(status_code=400, detail=detail)
    else:
        all_bars = _load_daily_bars(params["symbol"], params["lookback_days"] + warmup, None)
        bars = all_bars[-params["lookback_days"] :] if all_bars else []
        if len(bars) < 5:
            return {
                "ok": False,
                "error": "lake_unavailable",
                "detail": "no datalake daily bars for symbol",
                "via": "none",
            }
    if not bars:
        return {
            "ok": False,
            "error": "lake_unavailable",
            "detail": "no datalake daily bars for symbol",
            "via": "none",
        }
    instrument = Equity.of("NSE", str(params["symbol"]).removesuffix(".NS"))
    candles = _daily_candles(bars, instrument)
    try:
        strategy, driver_applied = _simulate_strategy(params, instrument)
    except SimulateValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    from tradex_interfaces.routes.chart import _backtest_driver_payload, _backtest_engine

    try:
        result = _backtest_engine(params["initial_capital"]).run(strategy, candles)
    except ValueError as exc:
        # Same surface as the chart backtest route: an unaffordable run is a
        # 422 with the engine's reason, not a silent flat curve or a 500.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = _backtest_driver_payload(result, candles)
    return {
        "params": params,
        "source": "datalake",
        "via": "core",
        # Honest application record (W4A T6 fix round): the echoed ``params``
        # above are the sanitised request; these flags state what the driver
        # actually consumed. Fees are the engine schedule (always on) — the
        # requested commission/slippage bps and position sizing are NOT
        # applied, and neither driver factory declares requested stop/target.
        "applied": {
            **driver_applied,
            "initial_capital": True,
            "stop_loss_pct": False,
            "take_profit_pct": False,
            "commission_bps": False,
            "slippage_bps": False,
            "position_size_pct": False,
            "fees": "engine_fee_schedule",
        },
        **payload,
        "start_date": str(bars[0]["time"]),
        "end_date": str(bars[-1]["time"]),
        "trading_days": len(candles),
    }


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
    return _simulate_response(await asyncio.to_thread(_run_simulate, body))


class LakePortfolioRequest(BaseModel):
    codes: list[str] = []
    days: int = 252
    fast_ma: int = 12
    slow_ma: int = 35
    initial_capital: float = 100000
    fee_rate: float = 0.0005


def _run_portfolio(body: LakePortfolioRequest) -> dict[str, Any]:
    codes = [str(c).strip().upper() for c in body.codes if str(c).strip()][:12]
    if not codes:
        codes = ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"]
    days = max(30, min(756, int(body.days or 252)))
    fast_ma = max(3, min(60, int(body.fast_ma or 12)))
    slow_ma = max(10, min(200, int(body.slow_ma or 35)))
    series: dict[str, list[dict[str, Any]]] = {}
    sources: dict[str, str] = {}
    for sym in codes:
        bars = _load_daily_bars(sym, days, None)
        series[sym] = bars
        sources[sym] = "datalake" if bars else "unavailable"
    from tradex_interfaces.routes.chart import (
        _backtest_driver_payload,
        _backtest_engine,
        _build_strategy,
    )

    results: dict[str, Any] = {}
    curves: dict[str, list[dict[str, Any]]] = {}
    total_fees = 0.0
    capital = Decimal(str(body.initial_capital))
    # S9: split the capital over the symbols that actually have bars — the
    # engine loop below skips the rest, so dividing by ``len(codes)`` seeded
    # every tradable engine under the requested capital when any code was
    # unavailable. The split stays Decimal so a fractional capital is not
    # truncated at the engine seam.
    tradable = [code for code in codes if sources.get(code) != "unavailable"]
    per_engine_capital = capital / len(tradable) if tradable else capital
    for sym in codes:
        sym_bars = series.get(sym) or []
        if not sym_bars:
            continue
        instrument = Equity.of("NSE", sym.removesuffix(".NS"))
        candles = _daily_candles(sym_bars, instrument)
        strategy = _build_strategy(
            "sma_cross", instrument, {"fast": fast_ma, "slow": slow_ma}
        )
        try:
            driver_result = _backtest_engine(per_engine_capital).run(
                strategy, candles
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        payload = _backtest_driver_payload(driver_result, candles)
        results[sym] = payload
        curves[sym] = payload["equity_curve"]
        total_fees += float(payload["metrics"].get("total_fees") or 0)
    combined = _align_equity_curves(curves)
    return {
        "codes": codes,
        "days": days,
        "fast_ma": fast_ma,
        "slow_ma": slow_ma,
        "source_by_symbol": sources,
        "via": "core",
        # fee_rate is echoed by the request shape only: driver fees are the
        # engine schedule, not the requested rate (W4A T6 fix round).
        "applied": {
            "driver": "sma_cross",
            "fast_ma": True,
            "slow_ma": True,
            "initial_capital": True,
            "fee_rate": False,
            "fees": "engine_fee_schedule",
        },
        "results": results,
        "equity_curve": combined,
        "final_equity": combined[-1]["equity"] if combined else float(capital),
        "total_fees": round(total_fees, 2),
    }


@router.post(
    "/simulate-portfolio",
    response_model=LakeSimulatePortfolioResponse,
)
async def lake_simulate_portfolio(body: LakePortfolioRequest) -> LakeSimulatePortfolioResponse:
    return LakeSimulatePortfolioResponse.model_validate(
        await asyncio.to_thread(_run_portfolio, body)
    )


def _rank_array(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda p: p[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def compute_corr(x: list[float], y: list[float], method: str = "pearson") -> float | None:
    """TS ``computeCorr`` parity: rounded to 4 decimals, null on degenerate input."""
    if len(x) != len(y) or len(x) < 3:
        return None
    a = _rank_array(x) if method == "spearman" else list(x)
    b = _rank_array(y) if method == "spearman" else list(y)
    n = len(a)
    mean_a = sum(a) / n
    mean_b = sum(b) / n
    num = 0.0
    den_a = 0.0
    den_b = 0.0
    for i in range(n):
        da = a[i] - mean_a
        db = b[i] - mean_b
        num += da * db
        den_a += da * da
        den_b += db * db
    if den_a <= 1e-14 or den_b <= 1e-14:
        return None
    return round(max(-1.0, min(1.0, num / math.sqrt(den_a * den_b))) + 0.0, 4)


def compute_correlation(
    series_map: dict[str, list[dict[str, Any]]],
    unique_codes: list[str],
    days: int,
    method: str,
    include_regime: bool = True,
) -> dict[str, Any]:
    """TS ``computeCorrelationAnalysis`` compute core (no diagnostics).

    Alignment: date intersection across available series; when common
    dates fall below 25, fall back to trailing index alignment. Missing
    series (empty or under 2 bars) null their matrix row and column.
    """
    missing = [c for c in unique_codes if len(series_map.get(c) or []) < 2]
    missing_set = set(missing)
    available = [c for c in unique_codes if c not in missing_set]

    date_sets = [{b["time"] for b in (series_map.get(c) or [])} for c in available]
    common_dates: list[str] = []
    if date_sets:
        common_dates = sorted(d for d in date_sets[0] if all(d in s for s in date_sets[1:]))
    use_index_align = bool(available) and len(common_dates) < 25
    aligned_len = (
        min((len(series_map.get(c) or []) for c in available), default=0)
        if use_index_align
        else len(common_dates)
    )

    returns_by_code: dict[str, list[float]] = {}
    for sym in available:
        bars = series_map.get(sym) or []
        if use_index_align:
            closes = [float(b["close"]) for b in bars[-aligned_len:]] if aligned_len else []
        else:
            by_date = {b["time"]: float(b["close"]) for b in bars}
            closes = [by_date[d] for d in common_dates]
        rets: list[float] = []
        for i in range(1, len(closes)):
            rets.append((closes[i] - closes[i - 1]) / max(1e-9, closes[i - 1]))
        returns_by_code[sym] = rets

    return_dates: list[str] = []
    if use_index_align and available and aligned_len > 1:
        ref_bars = (series_map.get(available[0]) or [])[-aligned_len:]
        return_dates = [b["time"] for b in ref_bars[1:]]
    else:
        return_dates = list(common_dates[1:])

    matrix: list[list[float | None]] = []
    for i, row_sym in enumerate(unique_codes):
        row: list[float | None] = []
        for j, col_sym in enumerate(unique_codes):
            if row_sym in missing_set or col_sym in missing_set:
                row.append(None)
            elif i == j:
                row.append(1)
            else:
                row.append(
                    compute_corr(
                        returns_by_code.get(row_sym, []), returns_by_code.get(col_sym, []), method
                    )
                )
        matrix.append(row)

    regime: dict[str, Any] | None = None
    if include_regime and len(available) >= 2 and len(return_dates) >= 25:
        corr_window = min(20, max(10, len(return_dates) // 5))
        smooth_window = 5
        edge_threshold = 0.55
        enter_threshold = 0.65
        exit_threshold = 0.45
        pairs = len(available) * (len(available) - 1) / 2
        density: list[float | None] = []
        for t in range(len(return_dates)):
            if t < corr_window - 1:
                density.append(None)
                continue
            active = 0
            for i in range(len(available)):
                for j in range(i + 1, len(available)):
                    xi = returns_by_code[available[i]][t - corr_window + 1 : t + 1]
                    xj = returns_by_code[available[j]][t - corr_window + 1 : t + 1]
                    c = compute_corr(xi, xj, "pearson")
                    if c is not None and abs(c) >= edge_threshold:
                        active += 1
            density.append(round(active / max(1, pairs), 4))
        smoothed: list[float | None] = []
        for idx in range(len(density)):
            win = [v for v in density[max(0, idx - smooth_window + 1) : idx + 1] if v is not None]
            smoothed.append(round(sum(win) / len(win), 4) if win else None)
        fused: list[int] = []
        episodes: list[dict[str, Any]] = []
        is_fused = False
        for i, v in enumerate(smoothed):
            if not is_fused and v is not None and v >= enter_threshold:
                is_fused = True
                episodes.append({"start": return_dates[i], "end": None})
            elif is_fused and v is not None and v <= exit_threshold:
                is_fused = False
                if episodes and episodes[-1]["end"] is None:
                    episodes[-1]["end"] = return_dates[i]
            fused.append(1 if is_fused else 0)
        regime = {
            "labels": available,
            "dates": return_dates,
            "density": density,
            "smoothed": smoothed,
            "fused": fused,
            "episodes": episodes,
            "params": {
                "days": days,
                "corr_window": corr_window,
                "edge_threshold": edge_threshold,
                "smooth_window": smooth_window,
                "enter_threshold": enter_threshold,
                "exit_threshold": exit_threshold,
            },
        }

    return {
        "correlation": {"labels": unique_codes, "matrix": matrix},
        "regime": regime,
        "errors": {},
        "coverage": {
            "requested": unique_codes,
            "missing": missing,
            "observations": len(return_dates),
            "first_date": return_dates[0] if return_dates else None,
            "last_date": return_dates[-1] if return_dates else None,
        },
    }


class LakeCorrelationRequest(BaseModel):
    codes: list[str] = []
    days: int = 180
    method: str = "pearson"
    include_regime: bool = True


def _run_correlation(body: LakeCorrelationRequest) -> dict[str, Any]:
    unique_codes: list[str] = []
    for raw in body.codes:
        sym = str(raw).strip().upper()
        if sym and sym not in unique_codes:
            unique_codes.append(sym)
    days = max(30, min(730, int(body.days or 180)))
    method = "spearman" if str(body.method or "pearson").lower() == "spearman" else "pearson"
    series_map = _load_daily_bars_batch(unique_codes, max(40, days), None)
    result = compute_correlation(series_map, unique_codes, days, method, bool(body.include_regime))
    return {**result, "via": "core"}


@router.post(
    "/correlation",
    response_model=LakeCorrelationResponse,
)
async def lake_correlation(body: LakeCorrelationRequest) -> LakeCorrelationResponse:
    codes_key = tuple(str(c).strip().upper() for c in body.codes if str(c).strip())
    days = max(30, min(730, int(body.days or 180)))
    method = "spearman" if str(body.method or "pearson").lower() == "spearman" else "pearson"
    include_regime = bool(body.include_regime)
    cache_key = ("correlation", str(_ohlcv_base_path()), codes_key, days, method, include_regime)
    return LakeCorrelationResponse.model_validate(
        await asyncio.to_thread(_cached_lake_call, cache_key, lambda: _run_correlation(body))
    )


# Only strategies with a registered W3A driver factory (see
# ``_simulate_strategy``) are valid; listing an unbacked name here would
# promise a run the driver then refuses (W4A T6 fix round).
VALID_STRATEGIES = {
    "sma_crossover",
    "rsi_mean_reversion",
}

_SAFE_SYMBOL_RE = re.compile(r"^[A-Z0-9.\-^=/]{1,14}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SimulateValidationError(ValueError):
    """Mirror of the TS BacktestValidationError (400 surface)."""


def _parse_iso_date(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not _ISO_DATE_RE.match(trimmed):
        return None
    try:
        parsed = datetime.strptime(trimmed, "%Y-%m-%d").date()
    except ValueError:
        return None
    if parsed.isoformat() != trimmed:
        return None
    return trimmed


def _clamp_number(raw: Any, lo: float, hi: float, fallback: float) -> float:
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(n):
        return fallback
    return max(lo, min(hi, n))


def _clamp_int(raw: Any, lo: int, hi: int, fallback: int) -> int:
    return int(round(_clamp_number(raw, lo, hi, fallback)))


def _round2(n: float) -> float:
    if not math.isfinite(n):
        n = 0.0
    return round(n + 0.0, 2)


def sanitize_simulate_params(raw: dict[str, Any]) -> dict[str, Any]:
    """TS ``sanitizeBacktestParams`` parity, including clamps and errors."""
    raw_sym = str(raw.get("symbol") or "").strip().upper() or "RELIANCE.NS"
    if not _SAFE_SYMBOL_RE.match(raw_sym):
        raise SimulateValidationError(f"Unknown symbol: {raw_sym!r}")
    symbol = raw_sym

    raw_strategy = str(raw.get("strategy") or "").strip() or "sma_crossover"
    if raw_strategy not in VALID_STRATEGIES:
        raise SimulateValidationError(f"Unknown strategy: {raw_strategy!r}")
    strategy = raw_strategy

    fast_period = _clamp_int(
        raw.get("fast_period"), 2, 100, 14 if strategy == "rsi_mean_reversion" else 15
    )
    slow_period = _clamp_int(
        raw.get("slow_period"), 5, 220, 45 if strategy == "sma_crossover" else 20
    )
    if strategy == "sma_crossover" and fast_period >= slow_period:
        slow_period = min(220, fast_period + 10)

    rsi_oversold = _clamp_number(raw.get("rsi_oversold"), 10, 45, 32)
    rsi_overbought = _clamp_number(raw.get("rsi_overbought"), 55, 90, 68)
    if rsi_oversold >= rsi_overbought:
        rsi_overbought = min(90, rsi_oversold + 20)

    today_iso = date.today().isoformat()
    start_date = _parse_iso_date(raw.get("start_date"))
    end_date = _parse_iso_date(raw.get("end_date"))

    if start_date or end_date:
        if start_date and start_date < "2000-01-01":
            start_date = "2000-01-01"
        if end_date and end_date > today_iso:
            end_date = today_iso
        if not end_date:
            end_date = today_iso
        if not start_date:
            end_d = date.fromisoformat(end_date)
            start_date = (end_d - timedelta(days=365)).isoformat()
        if start_date >= end_date:
            raise SimulateValidationError("Start date must be earlier than end date.")
        span_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
        if span_days < 7:
            raise SimulateValidationError("Please choose a date range of at least 7 calendar days.")
        if span_days > 3655:
            raise SimulateValidationError("Date range cannot exceed 10 years.")

    return {
        "symbol": symbol,
        "strategy": strategy,
        "lookback_days": _clamp_int(raw.get("lookback_days"), 30, 1260, 252),
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": _clamp_number(raw.get("initial_capital"), 1000, 100_000_000, 100_000),
        "fast_period": fast_period,
        "slow_period": slow_period,
        "rsi_oversold": _round2(rsi_oversold),
        "rsi_overbought": _round2(rsi_overbought),
        "bollinger_std": _round2(_clamp_number(raw.get("bollinger_std"), 1.0, 3.5, 2.0)),
        "position_size_pct": _round2(_clamp_number(raw.get("position_size_pct"), 10, 100, 100)),
        "stop_loss_pct": _round2(_clamp_number(raw.get("stop_loss_pct"), 0, 50, 8)),
        "take_profit_pct": _round2(_clamp_number(raw.get("take_profit_pct"), 0, 150, 0)),
        "commission_bps": _round2(_clamp_number(raw.get("commission_bps"), 0, 100, 5)),
        "slippage_bps": _round2(_clamp_number(raw.get("slippage_bps"), 0, 100, 5)),
        "risk_free_rate_pct": _round2(_clamp_number(raw.get("risk_free_rate_pct"), 0, 15, 6.5)),
    }
