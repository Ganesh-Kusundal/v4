"""Volatility surface and no-arbitrage diagnostics (ports of optionsMath.ts surface/diagnose).

Observations are dicts ``{"strike", "time_to_expiry", "implied_volatility"}``.
"""

from __future__ import annotations

import math
from typing import Any

from tradex_analytics.options._jsnum import r as _r
from tradex_analytics.options._jsnum import to_fixed_str
from tradex_analytics.options.bsm import _finite, bsm_price_and_greeks


def _group(observations: list[dict[str, float]]) -> dict[float, list[tuple[float, float]]]:
    by_expiry: dict[float, list[tuple[float, float]]] = {}
    for o in observations:
        _finite(
            strike=o["strike"],
            time_to_expiry=o["time_to_expiry"],
            implied_volatility=o["implied_volatility"],
        )
        by_expiry.setdefault(o["time_to_expiry"], []).append((o["strike"], o["implied_volatility"]))
    for lst in by_expiry.values():
        lst.sort(key=lambda p: p[0])
    return by_expiry


def compute_volatility_surface(
    *,
    observations: list[dict[str, float]],
    spot: float,
    strikes: list[float] | None = None,
    expiries: list[float] | None = None,
) -> dict[str, Any]:
    _finite(spot=spot)
    by_expiry = _group(observations)
    strikes = sorted(strikes) if strikes else sorted({o["strike"] for o in observations})
    expiries = sorted(expiries) if expiries else sorted({o["time_to_expiry"] for o in observations})
    obs_map = {
        f"{to_fixed_str(o['strike'], 4)}_{to_fixed_str(o['time_to_expiry'], 6)}": o[
            "implied_volatility"
        ]
        for o in observations
    }
    avail = sorted(by_expiry)
    sp = max(1e-6, spot)

    def interp_strike(lst: list[tuple[float, float]], strike: float) -> float:
        if len(lst) == 1 or strike <= lst[0][0]:
            return lst[0][1]
        if strike >= lst[-1][0]:
            return lst[-1][1]
        for i in range(1, len(lst)):
            if strike <= lst[i][0]:
                x0, x1, x = (math.log(v / sp) for v in (lst[i - 1][0], lst[i][0], strike))
                w = 0.0 if abs(x1 - x0) < 1e-12 else (x - x0) / (x1 - x0)
                return lst[i - 1][1] + w * (lst[i][1] - lst[i - 1][1])
        return lst[-1][1]

    points = []
    for t in expiries:
        for k in strikes:
            exact = obs_map.get(f"{to_fixed_str(k, 4)}_{to_fixed_str(t, 6)}")
            source = "interpolated"
            if exact is not None:
                iv, source = exact, "observed"
            elif t in by_expiry:
                iv = interp_strike(by_expiry[t], k)
            else:
                if not avail:
                    raise ValueError("cannot interpolate a surface without observations")
                lo = max(0, sum(1 for e in avail if e <= t) - 1)
                t0, t1 = avail[lo], avail[min(len(avail) - 1, lo + 1)]
                iv0, iv1 = interp_strike(by_expiry[t0], k), interp_strike(by_expiry[t1], k)
                if abs(t1 - t0) < 1e-12:
                    iv = iv0
                else:
                    tv0, tv1 = iv0 * iv0 * t0, iv1 * iv1 * t1
                    tv = max(1e-8, tv0 + (t - t0) / (t1 - t0) * (tv1 - tv0))
                    iv = math.sqrt(tv / max(1e-6, t))
            points.append(
                {
                    "strike": k,
                    "time_to_expiry": t,
                    "implied_volatility": _r(iv, 6),
                    "total_variance": _r(iv * iv * t, 6),
                    "source": source,
                }
            )
    return {
        "strikes": strikes,
        "expiries": expiries,
        "interpolation": {
            "strike": "linear_iv_log_moneyness",
            "expiry": "linear_total_variance",
            "extrapolation": "rejected",
        },
        "points": points,
    }


def diagnose_volatility_surface(
    *,
    observations: list[dict[str, float]],
    spot: float,
    risk_free_rate: float,
    dividend_yield: float,
) -> dict[str, Any]:
    _finite(spot=spot, risk_free_rate=risk_free_rate, dividend_yield=dividend_yield)
    slices: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    total_vert = total_bfly = 0
    tol = max(1e-4, spot * 1e-4)
    for t, pts in sorted(_group(observations).items()):
        if len(pts) < 2:
            slices.append(
                {
                    "time_to_expiry": t,
                    "observations": len(pts),
                    "vertical_spreads": 0,
                    "butterflies": 0,
                    "status": "insufficient_points",
                    "reason": None,
                    "tolerance": None,
                }
            )
            continue
        calls = [
            (
                k,
                bsm_price_and_greeks("call", spot, k, t, risk_free_rate, iv, dividend_yield)[
                    "price"
                ],
            )
            for k, iv in pts
        ]
        disc = math.exp(-risk_free_rate * t)
        for (k0, p0), (k1, p1) in zip(calls, calls[1:]):
            spread, upper = p0 - p1, disc * (k1 - k0)
            if spread < -tol or spread > upper + tol:
                findings.append(
                    {
                        "kind": "vertical_spread_bounds",
                        "time_to_expiry": t,
                        "strikes": [k0, k1],
                        "value": _r(spread, 6),
                        "lower_bound": 0,
                        "upper_bound": _r(upper, 6),
                        "tolerance": tol,
                    }
                )
        for (k1, p1), (k2, p2), (k3, p3) in zip(calls, calls[1:], calls[2:]):
            w = (k3 - k2) / (k3 - k1)
            val = w * p1 + (1 - w) * p3 - p2
            if val < -tol:
                findings.append(
                    {
                        "kind": "butterfly_convexity",
                        "time_to_expiry": t,
                        "strikes": [k1, k2, k3],
                        "value": _r(val, 6),
                        "lower_bound": 0,
                        "upper_bound": None,
                        "tolerance": tol,
                    }
                )
        vert, bfly = len(calls) - 1, len(calls) - 2
        total_vert += vert
        total_bfly += bfly
        slices.append(
            {
                "time_to_expiry": t,
                "observations": len(pts),
                "vertical_spreads": vert,
                "butterflies": bfly,
                "status": "checked",
                "reason": None,
                "tolerance": tol,
            }
        )
    return {
        "basis": "european_bsm_calls",
        "scope": "observed_strikes_per_expiry",
        "parameters": {
            "spot": spot,
            "risk_free_rate": risk_free_rate,
            "dividend_yield": dividend_yield,
            "relative_price_tolerance": 1e-4,
        },
        "checked": {"vertical_spreads": total_vert, "butterflies": total_bfly},
        "slices": slices,
        "total_findings": len(findings),
        "limit": 50,
        "findings": findings[:50],
    }
