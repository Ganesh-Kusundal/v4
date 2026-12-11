"""Options maths: Black-Scholes, strategy payoff/compare, volatility surface and diagnostics."""

from tradex_analytics.options.bsm import bsm_price_and_greeks, norm_cdf, norm_pdf
from tradex_analytics.options.payoff import analyze_options_payoff, compare_options_strategies
from tradex_analytics.options.surface import compute_volatility_surface, diagnose_volatility_surface

__all__ = [
    "analyze_options_payoff",
    "bsm_price_and_greeks",
    "compare_options_strategies",
    "compute_volatility_surface",
    "diagnose_volatility_surface",
    "norm_cdf",
    "norm_pdf",
]
