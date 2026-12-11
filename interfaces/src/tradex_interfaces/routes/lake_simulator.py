"""Daily-bar lab simulator: core port of the BFF ``backtestEngine.ts``.

Spec 0007 P2 Task 1. Pure function over already-loaded daily bars; the
route layer owns bar loading. Semantics mirror the TS simulator exactly
(pinned by ``test_lake_simulate_parity.py`` goldens): prior-bar signal
executes at today's open, intrabar protection runs stop-before-target
over the whole bar including same-bar entries, gap-through fills at the
open, final bar closes at close.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, datetime, timedelta
from typing import Any

import duckdb
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from tradex_interfaces.auth.deps import require_auth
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
    _recent_parquet_files,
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

    months_back = max(3, min(48, int((int(limit_days) * 1.6) / 28) + 2))
    files, _ = _recent_parquet_files(months_back=months_back, symbols=valid_lake_syms)
    if not files:
        return {raw: [] for raw in symbols_raw}

    con = duckdb.connect()
    try:
        con.execute("SET enable_progress_bar = false;")
        con.execute("SET threads TO 4;")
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
            FROM read_parquet(?, hive_partitioning=true)
            WHERE 1=1 {where_end}
            GROUP BY symbol, dt
        )
        SELECT symbol, dt::VARCHAR AS time, open, high, low, close, volume
        FROM daily
        WHERE rn_desc <= {int(limit_days)}
        ORDER BY symbol ASC, dt ASC
        """
        cur = con.execute(sql, [files])
        by_lake: dict[str, list[dict[str, Any]]] = {s: [] for s in valid_lake_syms}
        for sym, time_str, o, h, low, c, v in cur.fetchall():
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
        con.close()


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
    cat, svc = _make_query_service()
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
    result = simulate(bars, params)
    return {"params": params, "source": "datalake", "via": "core", **result}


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
    dependencies=[Depends(require_auth)],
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
    result = simulate_portfolio(
        series,
        codes,
        fast_ma,
        slow_ma,
        float(body.initial_capital),
        float(body.fee_rate),
    )
    return {
        "codes": codes,
        "days": days,
        "fast_ma": fast_ma,
        "slow_ma": slow_ma,
        "source_by_symbol": sources,
        "via": "core",
        **result,
    }


@router.post(
    "/simulate-portfolio",
    dependencies=[Depends(require_auth)],
    response_model=LakeSimulatePortfolioResponse,
)
async def lake_simulate_portfolio(body: LakePortfolioRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_run_portfolio, body)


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
    dependencies=[Depends(require_auth)],
    response_model=LakeCorrelationResponse,
)
async def lake_correlation(body: LakeCorrelationRequest) -> dict[str, Any]:
    codes_key = tuple(str(c).strip().upper() for c in body.codes if str(c).strip())
    days = max(30, min(730, int(body.days or 180)))
    method = "spearman" if str(body.method or "pearson").lower() == "spearman" else "pearson"
    include_regime = bool(body.include_regime)
    cache_key = ("correlation", str(_ohlcv_base_path()), codes_key, days, method, include_regime)
    return await asyncio.to_thread(_cached_lake_call, cache_key, lambda: _run_correlation(body))


def simulate_portfolio(
    price_series: dict[str, list[dict[str, Any]]],
    codes: list[str],
    fast_ma: int,
    slow_ma: int,
    initial_capital: float = 100_000,
    fee_rate: float = 0.0005,
) -> dict[str, Any]:
    """TS ``simulateSeededPortfolio`` parity: equal-weight dual-MA portfolio.

    Signals form at close i and execute at bar i+1's open. Buys spend an
    equal cash slice with integer shares, fees hit cash immediately, and
    anything open at the end force-closes at the final close so win rate
    is realized. Alignment is an inner join on the dates every symbol has.
    """
    sma_fast: dict[str, dict[str, float]] = {}
    sma_slow: dict[str, dict[str, float]] = {}
    for sym in codes:
        bars = price_series.get(sym) or []
        closes = [float(b["close"]) for b in bars]
        fast_vals = _sma(closes, fast_ma)
        slow_vals = _sma(closes, slow_ma)
        sma_fast[sym] = {bars[i]["time"]: v for i, v in enumerate(fast_vals) if v is not None}
        sma_slow[sym] = {bars[i]["time"]: v for i, v in enumerate(slow_vals) if v is not None}

    # Inner join on dates: each symbol's bar for a shared date, never by position.
    index = {c: {b["time"]: i for i, b in enumerate(price_series.get(c) or [])} for c in codes}
    primary_bars = (price_series.get(codes[0]) or []) if codes else []
    aligned_dates = [
        b["time"] for b in primary_bars if all(b["time"] in index[c] for c in codes)
    ]
    min_len = len(aligned_dates)

    def offset(sym: str, i: int) -> int:
        return index[sym][aligned_dates[i]]

    cash = float(initial_capital)
    peak = float(initial_capital)
    max_dd = 0.0
    total_fees = 0.0
    equity_curve: list[dict[str, Any]] = []
    daily_rets: list[float] = []
    trade_markers: list[dict[str, Any]] = []
    trade_log: list[dict[str, str]] = []
    trades_csv: list[dict[str, str]] = []
    positions_csv: list[dict[str, str]] = []
    targets_csv: list[dict[str, str]] = []
    held_qty: dict[str, int] = {}
    entry_price: dict[str, float] = {}
    entry_fee: dict[str, float] = {}
    wins = 0
    total_closed = 0
    pending: dict[str, str] = {}

    for i in range(min_len):
        dt = aligned_dates[i]
        for sym in codes:
            action = pending.pop(sym, None)
            if action is None:
                continue
            bar = (price_series.get(sym) or [])[offset(sym, i)]
            exec_price = float(bar["open"]) if float(bar["open"]) > 0 else float(bar["close"])
            if action == "BUY" and sym not in held_qty:
                budget = cash / max(1, len(codes))
                fee = budget * fee_rate
                qty = max(1, math.floor((budget - fee) / exec_price)) if exec_price > 0 else 0
                cost = qty * exec_price + fee
                if qty > 0 and cost <= cash:
                    cash -= cost
                    total_fees += fee
                    held_qty[sym] = qty
                    entry_price[sym] = exec_price
                    entry_fee[sym] = fee
                    trade_markers.append(
                        {
                            "time": dt,
                            "code": sym,
                            "side": "BUY",
                            "price": exec_price,
                            "qty": qty,
                            "reason": f"SMA{fast_ma} crossed above SMA{slow_ma} (prior close)",
                        }
                    )
                    row = {
                        "timestamp": dt,
                        "symbol": sym,
                        "side": "BUY",
                        "price": f"{exec_price:.2f}",
                        "qty": str(qty),
                        "fee": f"{fee:.2f}",
                        "pnl": "0.00",
                    }
                    trade_log.append(row)
                    trades_csv.append(row)
            elif action == "SELL" and sym in held_qty:
                qty = held_qty[sym]
                ep = entry_price.get(sym, exec_price)
                ef = entry_fee.get(sym, 0.0)
                fee = qty * exec_price * fee_rate
                pnl = (exec_price - ep) * qty - ef - fee
                cash += qty * exec_price - fee
                total_fees += fee
                total_closed += 1
                if pnl > 0:
                    wins += 1
                del held_qty[sym]
                entry_price.pop(sym, None)
                entry_fee.pop(sym, None)
                trade_markers.append(
                    {
                        "time": dt,
                        "code": sym,
                        "side": "SELL",
                        "price": exec_price,
                        "qty": qty,
                        "reason": f"SMA{fast_ma} crossed below SMA{slow_ma} (prior close)",
                    }
                )
                row = {
                    "timestamp": dt,
                    "symbol": sym,
                    "side": "SELL",
                    "price": f"{exec_price:.2f}",
                    "qty": str(qty),
                    "fee": f"{fee:.2f}",
                    "pnl": f"{pnl:.2f}",
                }
                trade_log.append(row)
                trades_csv.append(row)

        holdings = 0.0
        for sym in codes:
            qty = held_qty.get(sym)
            if qty:
                holdings += qty * float((price_series.get(sym) or [])[offset(sym, i)]["close"])
        equity = cash + holdings
        if equity > peak:
            peak = equity
        dd = (equity - peak) / peak if peak > 0 else 0.0
        if dd < max_dd:
            max_dd = dd
        prev_equity = equity_curve[-1]["equity"] if equity_curve else float(initial_capital)
        daily_rets.append(0.0 if i == 0 else (equity / prev_equity - 1 if prev_equity > 0 else 0.0))
        equity_curve.append({"time": dt, "equity": _round2(equity), "drawdown": round(dd, 5)})

        if i < min_len - 1:
            for sym in codes:
                f = sma_fast.get(sym, {}).get(dt)
                s = sma_slow.get(sym, {}).get(dt)
                if f is None or s is None:
                    continue
                if sym not in held_qty and f > s * 1.002:
                    pending[sym] = "BUY"
                elif sym in held_qty and f < s * 0.998:
                    pending[sym] = "SELL"

        pos_row: dict[str, str] = {"timestamp": dt}
        tgt_row: dict[str, str] = {"timestamp": dt}
        for sym in codes:
            w = f"{1 / len(codes):.4f}" if sym in held_qty else "0.0000"
            pos_row[sym] = w
            tgt_row[sym] = w
        positions_csv.append(pos_row)
        targets_csv.append(tgt_row)

    final_date = aligned_dates[min_len - 1] if min_len > 0 else ""
    for sym in codes:
        qty = held_qty.get(sym)
        if not qty:
            continue
        bars = price_series.get(sym) or []
        exec_price = float(bars[-1]["close"]) if bars else 0.0
        if exec_price <= 0:
            continue
        ep = entry_price.get(sym, exec_price)
        ef = entry_fee.get(sym, 0.0)
        fee = qty * exec_price * fee_rate
        pnl = (exec_price - ep) * qty - ef - fee
        cash += qty * exec_price - fee
        total_fees += fee
        total_closed += 1
        if pnl > 0:
            wins += 1
        del held_qty[sym]
        trade_markers.append(
            {
                "time": final_date,
                "code": sym,
                "side": "SELL",
                "price": exec_price,
                "qty": qty,
                "reason": "end_of_window",
            }
        )
        row = {
            "timestamp": final_date,
            "symbol": sym,
            "side": "SELL",
            "price": f"{exec_price:.2f}",
            "qty": str(qty),
            "fee": f"{fee:.2f}",
            "pnl": f"{pnl:.2f}",
        }
        trade_log.append(row)
        trades_csv.append(row)
    if equity_curve:
        equity_curve[-1] = {**equity_curve[-1], "equity": _round2(cash)}

    return {
        "equity_curve": equity_curve,
        "daily_rets": daily_rets,
        "positions_csv": positions_csv,
        "targets_csv": targets_csv,
        "trade_log": trade_log,
        "trades_csv": trades_csv,
        "trade_markers": trade_markers,
        "final_equity": cash,
        "max_drawdown": max_dd,
        "total_fees": total_fees,
        "wins": wins,
        "total_closed": total_closed,
        "min_len": min_len,
    }


VALID_STRATEGIES = {
    "sma_crossover",
    "rsi_mean_reversion",
    "breakout_channel",
    "bollinger_reversion",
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


def _sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        if i >= period - 1:
            out[i] = total / period
    return out


def _rsi(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    gain_sum = 0.0
    loss_sum = 0.0
    for i in range(1, period + 1):
        diff = values[i] - values[i - 1]
        if diff >= 0:
            gain_sum += diff
        else:
            loss_sum -= diff
    avg_gain = gain_sum / period
    avg_loss = loss_sum / period
    out[period] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, len(values)):
        diff = values[i] - values[i - 1]
        gain = diff if diff > 0 else 0.0
        loss = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return out


def _bollinger(
    values: list[float], period: int, std_mult: float
) -> list[tuple[float, float, float] | None]:
    out: list[tuple[float, float, float] | None] = [None] * len(values)
    for i in range(period - 1, len(values)):
        mean = sum(values[j] for j in range(i - period + 1, i + 1)) / period
        var_sum = sum((values[j] - mean) ** 2 for j in range(i - period + 1, i + 1))
        sd = math.sqrt(var_sum / period)
        out[i] = (mean, mean + std_mult * sd, mean - std_mult * sd)
    return out


def _build_signals(bars: list[dict[str, Any]], params: dict[str, Any]) -> list[int]:
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    signals = [0] * len(bars)
    strategy = params["strategy"]

    if strategy == "sma_crossover":
        fast = _sma(closes, int(params["fast_period"]))
        slow = _sma(closes, int(params["slow_period"]))
        for i in range(1, len(bars)):
            f, s = fast[i], slow[i]
            if f is None or s is None:
                continue
            signals[i] = 1 if f > s else -1
        return signals

    if strategy == "rsi_mean_reversion":
        rsi = _rsi(closes, int(params["fast_period"]))
        for i in range(len(bars)):
            r = rsi[i]
            if r is None:
                continue
            if r <= params["rsi_oversold"]:
                signals[i] = 1
            elif r >= params["rsi_overbought"]:
                signals[i] = -1
        return signals

    if strategy == "breakout_channel":
        entry_len = int(params["slow_period"])
        exit_len = max(2, min(int(params["fast_period"]), entry_len))
        for i in range(entry_len, len(bars)):
            prev_high = max(highs[j] for j in range(i - entry_len, i))
            prev_low = min(lows[j] for j in range(i - exit_len, i))
            if closes[i] > prev_high:
                signals[i] = 1
            elif closes[i] < prev_low:
                signals[i] = -1
        return signals

    bands = _bollinger(closes, int(params["fast_period"]), float(params["bollinger_std"]))
    for i in range(len(bars)):
        band = bands[i]
        if band is None:
            continue
        _mid, _upper, lower = band
        if closes[i] <= lower:
            signals[i] = 1
        elif closes[i] >= band[0]:
            signals[i] = -1
    return signals


def _currency_for_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    if (
        s.endswith(".NS")
        or s.endswith(".BO")
        or s.startswith("^NSE")
        or s.startswith("^BSE")
        or s.startswith("^CNX")
        or s == "^INDIAVIX"
    ):
        return "INR"
    return "USD"


def simulate(bars: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
    """TS ``simulateBacktest`` parity over daily bars (pure core)."""
    signals = _build_signals(bars, params)
    fee_rate = (float(params["commission_bps"]) + float(params["slippage_bps"])) / 10_000
    alloc_frac = float(params["position_size_pct"]) / 100
    rf_daily = float(params["risk_free_rate_pct"]) / 100 / 252
    initial_capital = float(params["initial_capital"])

    cash = initial_capital
    shares = 0.0
    entry_price = 0.0
    entry_date = ""
    entry_index = -1
    entry_fee = 0.0
    total_fees = 0.0
    invested_days = 0

    first_close = float(bars[0]["close"]) if bars else 1.0
    if not first_close:
        first_close = 1.0
    bench_shares = initial_capital / first_close

    peak_strategy = initial_capital
    peak_benchmark = initial_capital
    max_dd = 0.0
    dd_streak = 0
    max_dd_duration = 0

    trades: list[dict[str, Any]] = []
    daily_returns: list[float] = []
    curve: list[dict[str, Any]] = []
    prev_equity = initial_capital

    def close_position(i: int, fill_price: float, reason: str) -> None:
        nonlocal cash, shares, entry_price, entry_date, entry_index, entry_fee, total_fees
        gross = shares * fill_price
        exit_fee = gross * fee_rate
        net = gross - exit_fee
        entry_cost = shares * entry_price + entry_fee
        pnl = net - entry_cost
        ret_pct = (pnl / entry_cost) * 100 if entry_cost > 0 else 0.0
        cash += net
        total_fees += exit_fee
        trades.append(
            {
                "trade_no": len(trades) + 1,
                "entry_date": entry_date,
                "exit_date": bars[i]["time"],
                "entry_price": _round2(entry_price),
                "exit_price": _round2(fill_price),
                "shares": round(shares, 4),
                "pnl": _round2(pnl),
                "pnl_usd": _round2(pnl),
                "return_pct": _round2(ret_pct),
                "holding_days": max(1, i - entry_index),
                "exit_reason": reason,
            }
        )
        shares = 0.0
        entry_price = 0.0
        entry_date = ""
        entry_index = -1
        entry_fee = 0.0

    last_index = len(bars) - 1
    for i, bar in enumerate(bars):
        sig = signals[i - 1] if i > 0 else 0
        open_px = float(bar["open"])
        exec_price = open_px if open_px > 0 else float(bar["close"])

        exited_at_open = False
        if shares > 0 and sig == -1:
            close_position(i, exec_price, "signal")
            exited_at_open = True
        if not exited_at_open and shares == 0 and sig == 1 and i < last_index:
            budget = cash * alloc_frac
            buy_fee = budget * fee_rate
            deployable = max(0.0, budget - buy_fee)
            if deployable > 0 and exec_price > 0:
                shares = deployable / exec_price
                cash -= budget
                entry_price = exec_price
                entry_date = bar["time"]
                entry_index = i
                entry_fee = buy_fee
                total_fees += buy_fee

        if shares > 0 and i < last_index:
            stop_level = (
                entry_price * (1 - float(params["stop_loss_pct"]) / 100)
                if float(params["stop_loss_pct"]) > 0
                else None
            )
            tp_level = (
                entry_price * (1 + float(params["take_profit_pct"]) / 100)
                if float(params["take_profit_pct"]) > 0
                else None
            )
            if stop_level is not None and float(bar["low"]) <= stop_level:
                close_position(i, min(exec_price, stop_level), "stop_loss")
            elif tp_level is not None and float(bar["high"]) >= tp_level:
                close_position(i, max(exec_price, tp_level), "take_profit")

        if i == last_index and shares > 0:
            close_position(i, float(bar["close"]), "end_of_window")

        if shares > 0:
            invested_days += 1

        close_px = float(bar["close"])
        strategy_equity = cash + shares * close_px
        benchmark_equity = bench_shares * close_px

        if strategy_equity > peak_strategy:
            peak_strategy = strategy_equity
            dd_streak = 0
        else:
            dd_streak += 1
            if dd_streak > max_dd_duration:
                max_dd_duration = dd_streak
        if benchmark_equity > peak_benchmark:
            peak_benchmark = benchmark_equity

        strat_dd_pct = ((strategy_equity / peak_strategy) - 1) * 100 if peak_strategy > 0 else 0.0
        bench_dd_pct = (
            ((benchmark_equity / peak_benchmark) - 1) * 100 if peak_benchmark > 0 else 0.0
        )
        if strat_dd_pct < max_dd:
            max_dd = strat_dd_pct

        daily_ret = 0.0 if i == 0 or prev_equity <= 0 else strategy_equity / prev_equity - 1
        if i > 0:
            daily_returns.append(daily_ret)
        prev_equity = strategy_equity

        rolling_sharpe: float | None = None
        if len(daily_returns) >= 20:
            win = daily_returns[-20:]
            mean = sum(win) / len(win)
            variance = sum((r - mean) ** 2 for r in win) / len(win)
            std = math.sqrt(variance)
            rolling_sharpe = (
                _round2(max(-6.0, min(6.0, ((mean - rf_daily) / std) * math.sqrt(252))))
                if std > 1e-9
                else 0
            )

        curve.append(
            {
                "date": bar["time"],
                "close": _round2(close_px),
                "strategy_equity": _round2(strategy_equity),
                "benchmark_equity": _round2(benchmark_equity),
                "strategy_return_pct": _round2(((strategy_equity / initial_capital) - 1) * 100),
                "benchmark_return_pct": _round2(((benchmark_equity / initial_capital) - 1) * 100),
                "strategy_drawdown_pct": _round2(strat_dd_pct),
                "benchmark_drawdown_pct": _round2(bench_dd_pct),
                "rolling_sharpe": rolling_sharpe,
                "position": 1 if shares > 0 else 0,
            }
        )

    monthly_map: dict[str, dict[str, float]] = {}
    prev_strat_eq = initial_capital
    prev_bench_eq = initial_capital
    for pt in curve:
        month_key = pt["date"][:7]
        existing = monthly_map.get(month_key)
        if existing is None:
            monthly_map[month_key] = {
                "startStrat": prev_strat_eq,
                "endStrat": pt["strategy_equity"],
                "startBench": prev_bench_eq,
                "endBench": pt["benchmark_equity"],
            }
        else:
            existing["endStrat"] = pt["strategy_equity"]
            existing["endBench"] = pt["benchmark_equity"]
        prev_strat_eq = pt["strategy_equity"]
        prev_bench_eq = pt["benchmark_equity"]

    monthly_returns = [
        {
            "month": month,
            "strategy_return_pct": _round2(
                ((v["endStrat"] / v["startStrat"]) - 1) * 100 if v["startStrat"] > 0 else 0.0
            ),
            "benchmark_return_pct": _round2(
                ((v["endBench"] / v["startBench"]) - 1) * 100 if v["startBench"] > 0 else 0.0
            ),
        }
        for month, v in monthly_map.items()
    ]

    final_equity = curve[-1]["strategy_equity"] if curve else initial_capital
    benchmark_final = curve[-1]["benchmark_equity"] if curve else initial_capital
    roi_pct = ((final_equity / initial_capital) - 1) * 100
    benchmark_roi_pct = ((benchmark_final / initial_capital) - 1) * 100
    years = max(1 / 252, len(bars) / 252)
    cagr_pct = (max(0.01, final_equity / initial_capital) ** (1 / years) - 1) * 100

    mean_daily = sum(daily_returns) / len(daily_returns) if daily_returns else 0.0
    if len(daily_returns) > 1:
        var_daily = sum((r - mean_daily) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
    else:
        var_daily = 0.0
    std_daily = math.sqrt(var_daily)
    ann_vol_pct = std_daily * math.sqrt(252) * 100
    sharpe = ((mean_daily - rf_daily) / std_daily) * math.sqrt(252) if std_daily > 1e-9 else 0.0

    downside_sq = sum((r - rf_daily) ** 2 for r in daily_returns if (r - rf_daily) < 0)
    downside_dev = math.sqrt(downside_sq / len(daily_returns)) if daily_returns else 0.0
    sortino = (
        ((mean_daily - rf_daily) / downside_dev) * math.sqrt(252) if downside_dev > 1e-9 else sharpe
    )
    calmar = cagr_pct / abs(max_dd) if abs(max_dd) > 0.05 else 0.0

    winners = [t for t in trades if t["pnl"] > 0]
    losers = [t for t in trades if t["pnl"] <= 0]
    gross_win = sum(t["pnl"] for t in winners)
    gross_loss = abs(sum(t["pnl"] for t in losers))
    profit_factor = _round2(gross_win / gross_loss) if gross_loss > 0 else None
    avg_win_pct = sum(t["return_pct"] for t in winners) / len(winners) if winners else 0.0
    avg_loss_pct = sum(t["return_pct"] for t in losers) / len(losers) if losers else 0.0

    return {
        "start_date": bars[0]["time"] if bars else "",
        "end_date": bars[-1]["time"] if bars else "",
        "trading_days": len(bars),
        "metrics": {
            "roi_pct": _round2(roi_pct),
            "cagr_pct": _round2(cagr_pct),
            "benchmark_roi_pct": _round2(benchmark_roi_pct),
            "alpha_pct": _round2(roi_pct - benchmark_roi_pct),
            "sharpe_ratio": _round2(sharpe),
            "sortino_ratio": _round2(sortino),
            "calmar_ratio": _round2(calmar),
            "annualized_vol_pct": _round2(ann_vol_pct),
            "max_drawdown_pct": _round2(max_dd),
            "max_drawdown_duration_days": max_dd_duration,
            "current_drawdown_pct": _round2(curve[-1]["strategy_drawdown_pct"] if curve else 0.0),
            "final_equity": _round2(final_equity),
            "benchmark_final_equity": _round2(benchmark_final),
            "currency": _currency_for_symbol(str(params["symbol"])),
            "net_profit": _round2(final_equity - initial_capital),
            "net_profit_usd": _round2(final_equity - initial_capital),
            "total_trades": len(trades),
            "winning_trades": len(winners),
            "losing_trades": len(losers),
            "win_rate_pct": _round2((len(winners) / len(trades)) * 100 if trades else 0.0),
            "profit_factor": profit_factor,
            "avg_win_pct": _round2(avg_win_pct),
            "avg_loss_pct": _round2(avg_loss_pct),
            "exposure_pct": _round2((invested_days / len(bars)) * 100 if bars else 0.0),
            "total_fees": _round2(total_fees),
            "total_fees_usd": _round2(total_fees),
        },
        "equity_curve": curve,
        "monthly_returns": monthly_returns,
        "trades": list(reversed(trades)),
    }
