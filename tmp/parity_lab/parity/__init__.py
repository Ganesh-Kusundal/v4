"""parity_lab — one causal engine, three drivers (replay/backtest/live).

Guarantee: replay, backtest and live feed the SAME decision engine the SAME
closed-bar sequence; only the bar source and feed timing differ. Fills are
resolved from the same 1m tape with the same T+6 rule the v2 worker uses.
"""
