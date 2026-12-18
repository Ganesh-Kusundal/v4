"""Strategy brain run functions: cost stress, rule set, square-off, warm-up.

Bars are 5-minute candles built in memory; no lake, no broker.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from tradex_agent.brain_runs import full_params, make_run_fn
from tradex_agent.tools import build_backtest_engine
from tradex_domain import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import STRATEGY_PARAM_GRIDS, RuleSet
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import DEFAULT_STOP_GAP_BPS
from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy

_DAY = date(2026, 9, 24)


def _bars(prices, *, symbol="ZZA", day=_DAY) -> list[Candle]:
    """One 5-minute bar per price from 09:15; open is the previous close."""
    out, prev = [], prices[0]
    start = datetime.combine(day, time(9, 15))
    for i, px in enumerate(prices):
        o, c = Decimal(str(prev)), Decimal(str(px))
        out.append(
            Candle(
                instrument=Equity.of("NSE", symbol),
                timeframe=Timeframe.M5,
                ohlc=OHLC(
                    open=Price(value=o),
                    high=Price(value=max(o, c) + Decimal("0.5")),
                    low=Price(value=min(o, c) - Decimal("0.5")),
                    close=Price(value=c),
                ),
                volume=Quantity(value=Decimal("1000")),
                timestamp=start + timedelta(minutes=5 * i),
            )
        )
        prev = px
    return out


def _zigzag(n=75):
    return [1000 + (20 if (i // 8) % 2 else -20) + i % 8 for i in range(n)]


def _falling(n=75):
    """Flat for 25 bars, then a steady fall: one cross down, no cross up."""
    return [1000.0 if i < 25 else 1000.0 - 2 * (i - 24) for i in range(n)]


def _run_engine(bars, **kw):
    engine = build_backtest_engine({"initial_capital": 1_000_000}, **kw)
    return engine.run(SmaCrossStrategy("s", bars[0].instrument, fast=3, slow=20), bars)


def _rules(**kw) -> RuleSet:
    params, window = {"fast": 3, "slow": 20}, ("09:15", "15:00")
    return RuleSet(strategy_id="sma_cross", params=params, entry_window=window, **kw)


def test_cost_multiplier_one_matches_the_engine_without_it():
    bars = _bars(_zigzag())
    plain, one = _run_engine(bars), _run_engine(bars, cost_multiplier=1.0)
    assert plain.fills
    assert all(f.get("order_id") for f in one.fills)
    assert all(f.get("order_id") for f in plain.fills)
    assert [{k: v for k, v in f.items() if k != "order_id"} for f in one.fills] == [
        {k: v for k, v in f.items() if k != "order_id"} for f in plain.fills
    ]
    assert one.total_fees == plain.total_fees
    assert one.equity_curve == plain.equity_curve
    engine = build_backtest_engine(cost_multiplier=1.0)
    # No wrapper in the 1x path: the stock calculator and the stock 5 bps rate.
    assert type(engine._fee_calculator) is FeeCalculator
    assert engine._slippage_model._pct == Decimal("5") / Decimal("10000")
    assert engine._stop_gap_bps == DEFAULT_STOP_GAP_BPS


def test_cost_multiplier_two_doubles_fees_and_slippage():
    bars = _bars(_zigzag())
    one, two = _run_engine(bars), _run_engine(bars, cost_multiplier=2.0)
    assert len(one.fills) == len(two.fills) > 0
    assert two.total_fees == pytest.approx(2 * one.total_fees, rel=1e-3)
    opens = {bar.timestamp: float(bar.ohlc.open.value) for bar in bars}
    first_one, first_two = one.fills[0], two.fills[0]
    assert first_one["time"] == first_two["time"]
    gap_one = first_one["price"] - opens[first_one["time"]]
    gap_two = first_two["price"] - opens[first_two["time"]]
    assert gap_one != 0
    assert gap_two == pytest.approx(2 * gap_one)
    # A stop exit's modelled gap past the trigger is slippage too.
    assert build_backtest_engine(cost_multiplier=2.0)._stop_gap_bps == 2 * DEFAULT_STOP_GAP_BPS


def test_run_fn_applies_the_rule_set():
    bars = _bars(_falling())
    run = make_run_fn()
    long_only = run(_rules(side="long"), bars)
    both = run(_rules(side="both"), bars)
    assert long_only.fills == []
    assert [s.reason for s in long_only.skipped] == ["side"]
    assert both.fills and both.fills[0]["side"] == "SELL"
    assert both.skipped == []


def test_run_fn_squares_off_at_15_00():
    bars = _bars(_falling())
    result = make_run_fn()(_rules(), bars)
    assert [f["side"] for f in result.fills] == ["SELL", "BUY"]
    assert result.fills[-1]["time"].time() == time(15, 0)
    assert result.end_positions == []


def test_run_fn_warmup_bars_prime_but_never_trade():
    falling = _bars(_falling())
    flat = _bars([float(falling[-1].ohlc.close.value)] * 30, day=_DAY + timedelta(days=1))
    result = make_run_fn()(_rules(), flat, warmup=falling)
    assert result.fills == []
    assert result.skipped == []
    assert len(result.equity_curve) == len(flat) + 1


def test_run_fn_trades_every_symbol_in_one_run():
    a, b = _bars(_falling(), symbol="ZZA"), _bars(_falling(), symbol="ZZB")
    bars = sorted(a + b, key=lambda c: c.timestamp)
    result = make_run_fn()(_rules(), bars)
    assert {f["instrument"] for f in result.fills} == {"NSE:ZZA", "NSE:ZZB"}
    # One shared account: one curve point per bar of either symbol.
    assert len(result.equity_curve) == len(bars) + 1


def test_a_breakout_the_gate_skipped_does_not_silence_the_symbol():
    warm = _bars([100.0] * 30, day=_DAY - timedelta(days=1))
    # 09:30 breaks out before the entry window opens; the price then holds well
    # inside that entry's would-be stop and target; 10:30 breaks out again.
    day = _bars([100.0] * 3 + [104.0] + [104.0, 105.0] * 5 + [104.0] + [106.5, 106.5, 106.5])
    rules = RuleSet(
        strategy_id="bracket_breakout", params={"lookback": 10}, entry_window=("09:45", "15:00")
    )
    result = make_run_fn()(rules, day, warmup=warm)
    skipped = [(s.time.time(), s.reason) for s in result.skipped]
    assert skipped[0] == (time(9, 30), "entry_window")
    assert all(t < time(9, 45) and reason == "entry_window" for t, reason in skipped)
    assert [(f["time"].time(), f["side"]) for f in result.fills][:1] == [(time(10, 35), "BUY")]


def test_every_tunable_default_is_in_the_grid():
    for strategy_id, grid in STRATEGY_PARAM_GRIDS.items():
        defaults = full_params(strategy_id)
        for name, values in grid.items():
            assert defaults[name] in values, (strategy_id, name)
    assert full_params("sma_cross", {"fast": 8}) == {"fast": 8, "slow": 20}


@pytest.mark.parametrize("multiplier", [1.0, 2.0])
def test_the_scorecard_is_net_of_the_fees_the_engine_charged(multiplier):
    from tradex_analytics.diagnostics import build_diagnostics

    bars = _bars(_zigzag())
    result = make_run_fn(cost_multiplier=multiplier)(_rules(), bars)
    assert result.end_positions == []  # squared off: every fee belongs to a closed trip
    card = build_diagnostics(result, bars).scorecard
    assert result.total_fees > 0
    assert float(card["fees"]) == pytest.approx(float(result.total_fees), abs=0.05)
    net = result.equity_curve[-1] - 1_000_000
    # The pairing prices trips at paise (q2), so a rupee of rounding over the run.
    assert float(card["net_pnl"]) == pytest.approx(net, abs=1.0)


def _days(n_days=5):
    """Waves with a drift, a gap each morning and uneven volume: every switch has work."""
    import math

    out = []
    for d in range(n_days):
        prices = [1000 + 8 * d + 15 * math.sin(i / 6) + 0.3 * i for i in range(75)]
        day = _bars(prices, day=_DAY + timedelta(days=d))
        out += [
            Candle(instrument=b.instrument, timeframe=b.timeframe, ohlc=b.ohlc,
                   volume=Quantity(value=Decimal(500 + 900 * ((i * 7) % 5))),
                   timestamp=b.timestamp)
            for i, b in enumerate(day)
        ]
    return out


@pytest.mark.parametrize("rules", [
    RuleSet(strategy_id="sma_cross", params=full_params("sma_cross")),
    RuleSet(strategy_id="sma_cross", params={"fast": 3, "slow": 20},
            regime_filter="supertrend", vwap_side="with", entry_window=("09:30", "14:30"),
            gap_max_pct=Decimal("2.0"), min_rel_volume=Decimal("1.2"), loss_cooldown_bars=3,
            time_exit_bars=10),
], ids=["seed", "every_switch_on"])
def test_no_look_ahead_a_run_cut_at_a_bar_agrees_with_the_full_run_up_to_it(rules):
    bars = _days()
    run = make_run_fn()
    full = run(rules, bars)
    assert full.fills and full.skipped  # both are compared, so both must exist
    for cut in (40, 100, 160, 230, 310):
        upto = bars[cut - 1].timestamp
        part = run(rules, bars[:cut])
        assert [
            {k: v for k, v in f.items() if k != "order_id"}
            for f in part.fills if f["time"] <= upto
        ] == [
            {k: v for k, v in f.items() if k != "order_id"}
            for f in full.fills if f["time"] <= upto
        ], cut
        assert part.skipped == [s for s in full.skipped if s.time <= upto], cut
