"""Strategy payoff analysis and comparison (ports of optionsMath.ts payoff/compare).

Legs are dicts ``{"option_type", "strike", "qty", "premium"?}``. Rate, volatility, multiplier and
commission are required arguments: nothing is defaulted into a number.
"""

from __future__ import annotations

from typing import Any

from tradex_analytics.options._jsnum import js_round
from tradex_analytics.options._jsnum import r as _r
from tradex_analytics.options.bsm import _finite, bsm_price_and_greeks


def analyze_options_payoff(
    *,
    legs: list[dict[str, Any]],
    entry_spot: float,
    expiry_days: float,
    risk_free_rate: float,
    volatility: float,
    multiplier: float,
    commission_rate: float,
    dividend_yield: float,
    underlying_qty: float = 0.0,
    spot_min: float | None = None,
    spot_max: float | None = None,
    spot_points: int = 121,
    scenario_iv_values: list[float] | None = None,
    expiry_spot_values: list[float] | None = None,
    alternatives: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    _finite(
        entry_spot=entry_spot,
        expiry_days=expiry_days,
        risk_free_rate=risk_free_rate,
        volatility=volatility,
        multiplier=multiplier,
        commission_rate=commission_rate,
        dividend_yield=dividend_yield,
        underlying_qty=underlying_qty,
    )
    if entry_spot <= 0 or expiry_days <= 0 or volatility <= 0 or multiplier <= 0:
        raise ValueError("entry_spot, expiry_days, volatility and multiplier must be positive")
    if not 0 <= commission_rate <= 0.5:
        raise ValueError("commission_rate must be within [0, 0.5]")
    for leg in legs:
        if leg.get("option_type") not in ("call", "put"):
            raise ValueError(f"bad option_type in leg {leg!r}")
        _finite(strike=leg["strike"], qty=leg["qty"])
        if leg.get("premium") is not None:
            _finite(premium=leg["premium"])

    s0 = max(0.01, float(entry_spot))
    expiry_days = max(1.0, float(expiry_days))
    big_t = expiry_days / 365
    r = float(risk_free_rate)
    vol = max(0.01, float(volatility))
    mult = max(1.0, float(multiplier))
    uq = float(underlying_qty)
    comm = float(commission_rate)

    priced = []
    for leg in legs:
        bsm = bsm_price_and_greeks(
            leg["option_type"], s0, leg["strike"], big_t, r, vol, dividend_yield
        )
        prem = leg["premium"] if leg.get("premium") is not None else bsm["price"]
        priced.append({**leg, "premium": prem, "bsm": bsm})

    strikes = [leg["strike"] for leg in priced]
    min_k = min([s0, *strikes])
    max_k = max([s0, *strikes])
    lo = max(0.01, spot_min) if spot_min is not None else max(0.01, min_k * 0.65)
    hi = max(lo + 1, spot_max) if spot_max is not None else max_k * 1.35
    n_pts = max(21, min(501, js_round(spot_points)))

    net_premium = 0.0
    gross = abs(uq) * s0 * mult
    greeks = {"delta": uq * mult, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    for leg in priced:
        net_premium += leg["qty"] * leg["premium"] * mult
        gross += abs(leg["qty"]) * leg["premium"] * mult
        for g in greeks:
            greeks[g] += leg["qty"] * leg["bsm"][g] * mult

    entry_commission = _r(gross * comm, 4)
    entry_cost = _r(net_premium + entry_commission, 4)
    entry_side = "flat" if abs(net_premium) < 1e-6 else "debit" if net_premium > 0 else "credit"

    def expiry_pnl_at(spot: float) -> float:
        payoff = uq * (spot - s0) * mult
        for leg in priced:
            k = leg["strike"]
            intrinsic = max(0.0, spot - k) if leg["option_type"] == "call" else max(0.0, k - spot)
            payoff += leg["qty"] * intrinsic * mult
        return _r(payoff - net_premium - entry_commission, 4)

    spots = [_r(lo + (hi - lo) * i / (n_pts - 1), 4) for i in range(n_pts)]
    # The TS source computes pnl from the unrounded grid spot, then rounds the spot for display.
    pnl = [expiry_pnl_at(lo + (hi - lo) * i / (n_pts - 1)) for i in range(n_pts)]

    breakevens: list[float] = []
    for i in range(1, len(spots)):
        y0, y1 = pnl[i - 1], pnl[i]
        if abs(y0) < 1e-6:
            breakevens.append(_r(spots[i - 1], 2))
        elif (y0 < 0 < y1) or (y0 > 0 > y1):
            breakevens.append(_r(spots[i - 1] + (-y0 / (y1 - y0)) * (spots[i] - spots[i - 1]), 2))

    high_slope = uq + sum(leg["qty"] for leg in priced if leg["option_type"] == "call")
    profit_unbounded, loss_unbounded = high_slope > 0, high_slope < 0

    eval_pnls = [expiry_pnl_at(p) for p in {0.0, lo, hi, s0, *strikes, *spots}]
    max_profit = None if profit_unbounded else _r(max(eval_pnls), 4)
    max_loss = None if loss_unbounded else _r(min(eval_pnls), 4)

    intervals: list[dict[str, Any]] = []
    in_profit = pnl[0] > 0
    seg_start = spots[0] if in_profit else 0.0
    for i in range(1, len(spots)):
        now = pnl[i] > 0
        if not in_profit and now:
            in_profit, seg_start = True, spots[i]
        elif in_profit and not now:
            in_profit = False
            intervals.append({"start": _r(seg_start, 2), "end": _r(spots[i], 2)})
    if in_profit:
        intervals.append(
            {"start": _r(seg_start, 2), "end": None if profit_unbounded else _r(spots[-1], 2)}
        )

    iv_values = (
        list(scenario_iv_values[:9])
        if scenario_iv_values
        else [max(0.05, _r(vol * 0.65, 3)), vol, _r(vol * 1.35, 3)]
    )
    mid_t = max(big_t * 0.5, 1 / 365)
    grid = [
        [
            _r(
                uq * (s - s0) * mult
                + sum(
                    leg["qty"]
                    * bsm_price_and_greeks(
                        leg["option_type"], s, leg["strike"], mid_t, r, iv, dividend_yield
                    )["price"]
                    * mult
                    for leg in priced
                )
                - net_premium
                - entry_commission,
                4,
            )
            for s in spots
        ]
        for iv in iv_values
    ]

    scen_spots = (
        expiry_spot_values
        if expiry_spot_values is not None
        else [s0 * 0.85, s0 * 0.95, s0, s0 * 1.05, s0 * 1.15]
    )
    denom = abs(entry_cost) if abs(entry_cost) > 1e-6 else None
    scenarios = []
    for s in scen_spots:
        p = expiry_pnl_at(s)
        frac = _r(p / denom, 4) if denom else None
        scenarios.append(
            {
                "spot": _r(s, 2),
                "pnl": p,
                "return_fraction": frac,
                "return_percent": _r(frac * 100, 2) if frac is not None else None,
            }
        )

    common: dict[str, Any] = dict(
        entry_spot=entry_spot,
        expiry_days=expiry_days,
        risk_free_rate=risk_free_rate,
        volatility=volatility,
        multiplier=multiplier,
        commission_rate=commission_rate,
        dividend_yield=dividend_yield,
        underlying_qty=underlying_qty,
        spot_min=spot_min,
        spot_max=spot_max,
        spot_points=spot_points,
        scenario_iv_values=scenario_iv_values,
        expiry_spot_values=expiry_spot_values,
    )
    alts = None
    if alternatives is not None:
        alts = []
        for alt in alternatives:
            sub = analyze_options_payoff(legs=alt["legs"], **common)
            alts.append(
                {
                    "label": alt["label"],
                    "status": "ok",
                    **{
                        k: sub[k]
                        for k in (
                            "inputs",
                            "summary",
                            "greeks",
                            "expiry_curve",
                            "scenario_grid",
                            "limitations",
                        )
                    },
                }
            )

    return {
        "status": "ok",
        "inputs": {
            "entry_spot": s0,
            "expiry_days": expiry_days,
            "risk_free_rate": r,
            "volatility": vol,
            "multiplier": mult,
            "underlying_qty": uq,
            "commission_rate": comm,
        },
        "summary": {
            "net_premium": _r(net_premium, 4),
            "entry_commission": entry_commission,
            "entry_cost": entry_cost,
            "entry_side": entry_side,
            "breakevens": breakevens,
            "breakeven_intervals": intervals,
            "max_profit": max_profit,
            "max_loss": max_loss,
            "profit_unbounded": profit_unbounded,
            "loss_unbounded": loss_unbounded,
        },
        "greeks": {
            "delta": _r(greeks["delta"], 4),
            "gamma": _r(greeks["gamma"], 6),
            "theta": _r(greeks["theta"], 4),
            "vega": _r(greeks["vega"], 4),
            "rho": _r(greeks["rho"], 4),
        },
        "expiry_scenarios": scenarios,
        "expiry_curve": {"spot": spots, "pnl": pnl},
        "scenario_grid": {"iv_values": iv_values, "spot": spots, "pnl": grid},
        "alternatives": alts,
        "comparisons": [],
        "limitations": [
            "European Black-Scholes-Merton model with constant risk-free rate "
            "and flat per-scenario volatility.",
            "Scenario P&L grid evaluates mid-life mark-to-market at 50% time remaining to expiry.",
        ],
    }


def compare_options_strategies(
    *, strategies: list[dict[str, Any]], baseline_index: int = 0, **params: Any
) -> dict[str, Any]:
    """``params`` are the ``analyze_options_payoff`` keyword arguments other than ``legs``."""
    if not strategies:
        raise ValueError("strategies must not be empty")
    idx = max(0, min(len(strategies) - 1, baseline_index))
    results = [(st["name"], analyze_options_payoff(legs=st["legs"], **params)) for st in strategies]
    base_name, base = results[idx]
    pnl_map, delta_map, grid_pnl, grid_delta = {}, {}, {}, {}
    for name, res in results:
        pnl_map[name] = res["expiry_curve"]["pnl"]
        delta_map[name] = [
            _r(v - base["expiry_curve"]["pnl"][i], 4) for i, v in enumerate(pnl_map[name])
        ]
        grid_pnl[name] = res["scenario_grid"]["pnl"]
        grid_delta[name] = [
            [_r(v - base["scenario_grid"]["pnl"][ri][ci], 4) for ci, v in enumerate(row)]
            for ri, row in enumerate(grid_pnl[name])
        ]
    return {
        "status": "ok",
        "comparison": {"baseline_index": idx, "baseline_name": base_name},
        "strategies": [{"name": n, "summary": res["summary"]} for n, res in results],
        "expiry_curve": {
            "spot": base["expiry_curve"]["spot"],
            "pnl": pnl_map,
            "delta_to_baseline": delta_map,
        },
        "scenario_grid": {
            "iv_values": base["scenario_grid"]["iv_values"],
            "spot": base["scenario_grid"]["spot"],
            "pnl": grid_pnl,
            "delta_to_baseline": grid_delta,
        },
        "limitations": [
            "All strategies evaluated on identical spot grid, expiry, "
            "and flat volatility assumptions."
        ],
    }
