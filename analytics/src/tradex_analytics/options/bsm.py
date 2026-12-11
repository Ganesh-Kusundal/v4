"""Black-Scholes-Merton price and Greeks (port of optionsMath.ts ``bsmPriceAndGreeks``)."""

from __future__ import annotations

import math
from typing import Literal

OptionType = Literal["call", "put"]


def _finite(**named: float) -> None:
    for name, v in named.items():
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            raise ValueError(f"{name} must be a finite number, got {v!r}")


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def norm_cdf(x: float) -> float:
    # Abramowitz-Stegun 7.1.26, identical to the TS source so parity is exact (~1e-7 abs error).
    ax = abs(x) / math.sqrt(2)
    t = 1 / (1 + 0.3275911 * ax)
    y = 1 - (
        ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592)
        * t
    ) * math.exp(-ax * ax)
    return 0.5 * (1 + (-1 if x < 0 else 1) * y)


def bsm_price_and_greeks(
    option_type: OptionType, S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0
) -> dict[str, float]:
    """Price and Greeks (theta per day, vega/rho per 1 point); inputs never defaulted."""
    if option_type not in ("call", "put"):
        raise ValueError(f"option_type must be 'call' or 'put', got {option_type!r}")
    _finite(S=S, K=K, T=T, r=r, sigma=sigma, q=q)
    if S <= 0 or K <= 0:
        raise ValueError("S and K must be positive")
    if T < 0 or sigma < 0:
        raise ValueError("T and sigma must be non-negative")
    t = max(T, 1e-6)  # expiry-day floor, as in the TS source
    sig = max(sigma, 1e-4)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(S / K) + (r - q + 0.5 * sig * sig) * t) / (sig * sqrt_t)
    d2 = d1 - sig * sqrt_t
    disc_r, disc_q = math.exp(-r * t), math.exp(-q * t)
    pdf1 = norm_pdf(d1)
    gamma = disc_q * pdf1 / (S * sig * sqrt_t)
    vega = S * disc_q * pdf1 * sqrt_t / 100
    decay = -(S * disc_q * pdf1 * sig) / (2 * sqrt_t)
    if option_type == "call":
        nd1, nd2 = norm_cdf(d1), norm_cdf(d2)
        price = S * disc_q * nd1 - K * disc_r * nd2
        delta = disc_q * nd1
        theta = (decay - r * K * disc_r * nd2 + q * S * disc_q * nd1) / 365
        rho = K * t * disc_r * nd2 / 100
    else:
        n_d1, n_d2 = norm_cdf(-d1), norm_cdf(-d2)
        price = K * disc_r * n_d2 - S * disc_q * n_d1
        delta = disc_q * (norm_cdf(d1) - 1)
        theta = (decay + r * K * disc_r * n_d2 - q * S * disc_q * n_d1) / 365
        rho = -K * t * disc_r * n_d2 / 100
    return {
        "price": max(0.0, price),
        "delta": delta,
        "gamma": gamma,
        "theta": theta,
        "vega": vega,
        "rho": rho,
    }
