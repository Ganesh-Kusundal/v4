"""Replay module — deterministic event replay and backtesting."""

from tradex_replay.backtest import (
    BacktestEngine,
    adv_provider_from_candles,
)
from tradex_replay.drivers import BacktestResult, ReplayRun, run_backtest
from tradex_replay.synthetic_ticks import SyntheticTickGenerator

__all__ = [
    "BacktestEngine",
    "BacktestResult",
    "ReplayRun",
    "SyntheticTickGenerator",
    "adv_provider_from_candles",
    "run_backtest",
]

