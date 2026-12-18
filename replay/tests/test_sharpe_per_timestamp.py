"""Sharpe-type statistics take one return per bar timestamp, not per event.

The engine marks equity once per candle event, so a run over N interleaved
symbols has N points per bar time; annualising those with the per-bar factor
scaled every Sharpe by about 1/sqrt(N). A symbol that never trades must not
move a Sharpe.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import partial

import pytest
from tradex_analytics.reports import sharpe_ratio
from tradex_domain import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.instruments import Equity
from tradex_replay.backtest import BacktestEngine
from tradex_replay.validation import generate_validation_report_by_date
from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy

_close = partial(pytest.approx, rel=1e-9, abs=1e-12)
_DAYS = [date(2026, 9, 21) + timedelta(days=d) for d in range(5)]


def _bars(symbol: str, price) -> list[Candle]:
    out, prev = [], None
    for day_no, day in enumerate(_DAYS):
        start = datetime.combine(day, time(9, 15))
        for i in range(75):
            px = Decimal(str(price(day_no * 75 + i)))
            o = px if prev is None else prev
            out.append(
                Candle(
                    instrument=Equity.of("NSE", symbol),
                    timeframe=Timeframe.M5,
                    ohlc=OHLC(
                        open=Price(value=o),
                        high=Price(value=max(o, px) + Decimal("0.5")),
                        low=Price(value=min(o, px) - Decimal("0.5")),
                        close=Price(value=px),
                    ),
                    volume=Quantity(value=Decimal("1000")),
                    timestamp=start + timedelta(minutes=5 * i),
                )
            )
            prev = px
    return out


_ALONE = _bars("ZZA", lambda i: 1000 + (20 if (i // 8) % 2 else -20) + i % 8)
_PAIR = sorted(_ALONE + _bars("ZZB", lambda i: 500), key=lambda c: c.timestamp)


def _run(params, bars):
    strategy = SmaCrossStrategy("s", _ALONE[0].instrument, fast=3, slow=20)
    return BacktestEngine(initial_capital=Decimal("1000000")).run(strategy, list(bars))


def _report(bars, symbols: int):
    return generate_validation_report_by_date(
        bars,
        strategy_id="sma_cross",
        parameters={},
        run_fn=_run,
        optimize_fn=lambda train: {},
        stress_run_fn=_run,
        deflated_sharpe=0.0,
        param_stability_share_of_grid=1.0,
        train_days=3,
        test_days=2,
        purge_bars=2 * symbols,  # the same stamps embargoed either way
        warmup_bars=21 * symbols,
    )


def test_a_symbol_that_never_trades_does_not_move_the_sharpe():
    alone, pair = _run({}, _ALONE), _run({}, _PAIR)
    assert alone.fills
    assert all(f.get("order_id") for f in pair.fills)
    assert all(f.get("order_id") for f in alone.fills)
    assert [{k: v for k, v in f.items() if k != "order_id"} for f in pair.fills] == [
        {k: v for k, v in f.items() if k != "order_id"} for f in alone.fills
    ]
    assert pair.equity_curve[-1] == alone.equity_curve[-1]
    assert len(pair.equity_curve) == len(_PAIR) + 1  # one mark per event, as before
    assert pair.sharpe == _close(alone.sharpe)
    assert pair.sortino == _close(alone.sortino)
    assert pair.volatility == _close(alone.volatility)
    assert _report(_PAIR, 2).oos_sharpe == _close(_report(_ALONE, 1).oos_sharpe)


def test_a_single_instrument_sharpe_is_the_per_bar_sharpe_unchanged():
    result = _run({}, _ALONE)
    curve = result.equity_curve
    returns = [(curve[i] - curve[i - 1]) / curve[i - 1] for i in range(1, len(curve))]
    assert result.sharpe == sharpe_ratio(returns, frequency="5m")
