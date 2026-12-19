"""The one gated-strategy composition the brain backtest and the live loader share."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from tradex_application.backtest_runs import BacktestTape
from tradex_application.rule_set_strategy import build_gated_strategy, full_params
from tradex_domain import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.timeframe import interval_seconds


def _bars(prices, symbol) -> list[Candle]:
    """One 5-minute bar per price from 09:15; open is the previous close."""
    out, prev = [], prices[0]
    start = datetime(2026, 9, 24, 9, 15)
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


def _two_symbol_bars() -> list[Candle]:
    zigzag = [1000 + (20 if (i // 8) % 2 else -20) + i % 8 for i in range(75)]
    falling = [1000.0 if i < 25 else 1000.0 - 2 * (i - 24) for i in range(75)]
    both = _bars(zigzag, "ZZA") + _bars(falling, "ZZB")
    return sorted(both, key=lambda c: c.timestamp)


_RULES = RuleSet(
    strategy_id="sma_cross", params={"fast": 3, "slow": 20}, side="long",
    entry_window=("09:30", "15:00"),
)

# Captured from make_run_fn()(_RULES, bars) before the composition moved here.
_PINNED_FILLS = [
    ("NSE:ZZA", time(11, 25), "BUY", 1021.5105),
    ("NSE:ZZA", time(12, 5), "SELL", 980.5095),
    ("NSE:ZZA", time(12, 45), "BUY", 1021.5105),
    ("NSE:ZZA", time(13, 25), "SELL", 980.5095),
    ("NSE:ZZA", time(14, 5), "BUY", 1021.5105),
    ("NSE:ZZA", time(14, 45), "SELL", 980.5095),
]
_PINNED_SKIPPED = [("NSE:ZZB", time(11, 20), "side"), ("NSE:ZZA", time(15, 20), "entry_window")]


def _engine_run(bars, **kw):
    from tradex_agent.tools import build_backtest_engine

    gated = build_gated_strategy(
        _RULES,
        {b.instrument.instrument_id: b.instrument for b in bars},
        interval_seconds=interval_seconds(bars[0].timeframe),
        **kw,
    )
    engine = build_backtest_engine(
        {"initial_capital": Decimal("1000000")}, risk_fraction=_RULES.risk_fraction
    )
    tape = BacktestTape(bars, warmup_count=0, window_start=bars[0].timestamp)
    return gated, engine.run(gated.strategy, tape)


def test_build_gated_strategy_matches_the_backtest_composition():
    from tradex_agent.brain_runs import make_run_fn

    bars = _two_symbol_bars()
    gated, result = _engine_run(bars)
    reference = make_run_fn()(_RULES, bars)
    fills = [(f["instrument"], f["time"].time(), f["side"], f["price"]) for f in result.fills]
    assert fills == _PINNED_FILLS
    skipped = [(s.instrument_id, s.time.time(), s.reason) for s in gated.gate.skipped]
    assert skipped == _PINNED_SKIPPED
    assert all(f.get("order_id") for f in result.fills)
    assert all(f.get("order_id") for f in reference.fills)
    assert [{k: v for k, v in f.items() if k != "order_id"} for f in result.fills] == [
        {k: v for k, v in f.items() if k != "order_id"} for f in reference.fills
    ]
    assert gated.gate.skipped == reference.skipped


def test_strategy_id_override():
    bars = _two_symbol_bars()
    default, _ = _engine_run(bars)
    assert default.strategy.strategy_id == "sma_cross"
    gated, result = _engine_run(bars, strategy_id="ruleset:x@abc")
    assert gated.strategy.strategy_id == "ruleset:x@abc"
    # The engine stamps the outer id on the fills, never the inner ``sma_cross_chart``.
    assert {f.strategy_id for f in result.fill_records} == {"ruleset:x@abc"}


def test_full_params_puts_overrides_on_the_defaults():
    assert full_params("sma_cross", {"fast": 8}) == {"fast": 8, "slow": 20}


def test_build_gated_strategy_without_square_off_returns_gate_directly():
    from tradex_domain.instruments import Equity
    from tradex_strategy.core.rule_gate import RuleGate

    inst = Equity.of("NSE", "RELIANCE")
    gated = build_gated_strategy(
        _RULES, {inst.instrument_id: inst}, interval_seconds=86400, square_off=None
    )
    assert isinstance(gated.strategy, RuleGate)
    assert gated.strategy is gated.gate
