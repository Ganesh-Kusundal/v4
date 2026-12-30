"""Rules of the HalfTrend momentum strategy, run through the real backtest engine.

The indicator is scripted (its own maths is golden-tested in ``analytics``), so
each case states the trend per 5-minute bar and reads the fills that follow.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from random import Random
from typing import Any

import pytest
from tradex_analytics.studies.studies_trend import halftrend as native_halftrend
from tradex_application.backtest_runs import BacktestTape
from tradex_domain import OHLC, Candle, Equity, Timeframe
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine
from tradex_strategy.extensions.strategies import halftrend_momentum as module

_INSTRUMENT = Equity.of("NSE", "RELIANCE")
_DAY = datetime(2026, 9, 24, 9, 15)
#: 75 + 25 earlier 5-minute bars, the minimum before the first entry.
_WARMUP = [(datetime(2026, 9, 22, 9, 15), 75), (datetime(2026, 9, 23, 9, 15), 25)]

Script = dict[str, dict[str, Any]]


def _minute(stamp: datetime, o: float, h: float, low: float, c: float) -> Candle:
    prices = [Price(value=Decimal(str(p))) for p in (o, h, low, c)]
    return Candle(
        instrument=_INSTRUMENT,
        timeframe=Timeframe.M1,
        ohlc=OHLC(*prices),
        volume=Quantity(value=Decimal(1000)),
        timestamp=stamp,
    )


def _tape(script: Script, monkeypatch: pytest.MonkeyPatch, minutes: int = 375) -> BacktestTape:
    """*script* maps a 5-minute bar's last minute to its ``bar`` (o, h, l, c),
    ``trend`` ("up"/"down") and ``level``; each stays until the next change."""
    lines: list[tuple[str, float]] = []
    tape: list[Candle] = []
    for start, count in _WARMUP:
        minutes_of_day = range(count * 5)
        tape += [_minute(start + timedelta(minutes=i), 100, 100, 100, 100) for i in minutes_of_day]
        lines += [("up", 5000.0)] * count
    warmup = len(tape)
    price, trend, level = 100.0, "up", 50.0
    for i in range(75):
        start = _DAY + timedelta(minutes=5 * i)
        step = script.get((start + timedelta(minutes=4)).strftime("%H:%M"), {})
        o, h, low, c = step.get("bar", (price,) * 4)
        trend, level, price = step.get("trend", trend), step.get("level", level), c
        lines.append((trend, level * 100))
        tape.append(_minute(start, o, h, low, o))
        tape += [_minute(start + timedelta(minutes=m), o, o, o, o) for m in (1, 2, 3)]
        tape.append(_minute(start + timedelta(minutes=4), o, max(o, c), min(o, c), c))

    def scripted(bars: list[Any]) -> dict[str, list[float | None]]:
        shown = lines[: len(bars)]
        return {
            "up": [v if side == "up" else None for side, v in shown],
            "down": [v if side == "down" else None for side, v in shown],
        }

    monkeypatch.setattr(module, "halftrend", scripted)
    return BacktestTape(tape[: warmup + minutes], warmup_count=warmup)


def _fills(tape: BacktestTape, policy: str = "ohlc", **params: Any) -> list[tuple[str, str, float]]:
    strategy = module.HalfTrendMomentumStrategy("ht", _INSTRUMENT, **params)
    result = BacktestEngine(
        initial_capital=1_000_000,
        max_order_value=Decimal(1_000_000),
        execution_policy=policy,
    ).run(strategy, tape)
    return [
        (f.timestamp.strftime("%H:%M"), f.side.value, float(f.price.value))
        for f in result.fill_records
    ]


#: A flat-bodied flip, which the first-entry rule lets straight through.
_DOWN, _UP = {"trend": "down", "level": 200.0}, {"trend": "up", "level": 50.0}


def test_flip_fills_at_the_next_minute_and_the_day_ends_flat(monkeypatch) -> None:
    tape = _tape({"10:04": _DOWN}, monkeypatch)
    assert _fills(tape) == [("10:05", "SELL", 100.0), ("15:15", "BUY", 100.0)]


def test_quantity_is_whole_shares_of_the_capital_share(monkeypatch) -> None:
    tape = _tape({"10:04": {**_DOWN, "bar": (300, 300, 300, 300)}}, monkeypatch)
    strategy = module.HalfTrendMomentumStrategy("ht", _INSTRUMENT, capital_per_stock=50_000)
    result = BacktestEngine().run(strategy, tape)
    assert result.fill_records[0].quantity.value == 158  # floor(50_000 * 0.95 / 300)


def test_five_minute_bars_start_at_the_session_open(monkeypatch) -> None:
    strategy = module.HalfTrendMomentumStrategy("ht", _INSTRUMENT)
    seen: list[int] = []
    monkeypatch.setattr(strategy, "_decide", lambda _ctx, _label: None)
    for i in range(12):
        price = 100 + i
        strategy.on_bar(None, _minute(_DAY + timedelta(minutes=i), price, price + 1, 99, price))
        seen.append(len(strategy._bars))
    assert seen == [0, 0, 0, 0, 1, 1, 1, 1, 1, 2, 2, 2]
    assert strategy._bars[0] == {
        "open": 10000.0, "high": 10500.0, "low": 9900.0, "close": 10400.0, "volume": 0.0,
    }
    # A bar whose last minute never traded is closed by the next bar, and
    # anything outside the session is not a bar at all.
    strategy.on_bar(None, _minute(_DAY + timedelta(minutes=20), 100, 100, 100, 100))
    assert len(strategy._bars) == 3
    strategy.on_bar(None, _minute(_DAY.replace(hour=16), 100, 100, 100, 100))
    assert len(strategy._bars) == 3


@pytest.mark.parametrize(("label", "trades"), [
    ("09:44", 0), ("09:49", 0), ("09:54", 2), ("13:59", 2), ("14:04", 0),
])
def test_entries_only_inside_the_window(label, trades, monkeypatch) -> None:
    assert len(_fills(_tape({label: _DOWN}, monkeypatch))) == trades


def test_entry_start_moves_the_window(monkeypatch) -> None:
    tape = _tape({"09:44": _DOWN}, monkeypatch)
    assert _fills(tape, entry_start="09:40")[0] == ("09:45", "SELL", 100.0)
    assert _fills(tape, entry_start="09:50") == []


def test_no_entry_before_one_hundred_bars(monkeypatch) -> None:
    tape = _tape({"10:04": _DOWN}, monkeypatch)
    short = BacktestTape(list(tape)[60 * 5 :], warmup_count=tape.warmup_count - 60 * 5)
    assert _fills(short) == []


@pytest.mark.parametrize(("low", "level", "enters"), [
    (99.6, 99.4, True),
    (99.3, 98.0, False),  # dipped more than 0.5% below the previous close
    (99.6, 99.0, False),  # stayed more than 0.5% above the line
    (99.6, 99.8, False),  # closed below the line
])
def test_bullish_pullback(low, level, enters, monkeypatch) -> None:
    script = {
        "10:04": {"bar": (99.6, 99.7, low, 99.7), "level": level},
        "10:09": {"level": 50.0},
    }
    fills = _fills(_tape(script, monkeypatch))
    assert [f[:2] for f in fills[:1]] == ([("10:05", "BUY")] if enters else [])


def test_bearish_pullback(monkeypatch) -> None:
    script = {
        "09:19": _DOWN,  # flipped before the window
        "10:04": {"bar": (100.4, 100.4, 100.3, 100.3), "level": 100.6},
        "10:09": {"level": 200.0},
    }
    assert _fills(_tape(script, monkeypatch))[0] == ("10:05", "SELL", 100.3)


def test_first_entry_on_an_opposite_candle_waits_for_a_confirming_one(monkeypatch) -> None:
    script = {
        "10:04": {**_DOWN, "bar": (100, 101, 100, 101)},  # sell flip, green
        "10:09": {"bar": (101, 102, 101, 102)},  # still green
        "10:14": {"bar": (102, 102, 100, 100)},  # red: go
    }
    assert _fills(_tape(script, monkeypatch))[0] == ("10:15", "SELL", 100.0)


def test_waiting_first_entry_is_dropped_when_the_trend_turns(monkeypatch) -> None:
    script = {
        "10:04": {**_DOWN, "bar": (100, 101, 100, 101)},
        "10:09": _UP,  # flat candle: the buy flip itself enters
    }
    assert _fills(_tape(script, monkeypatch))[0] == ("10:10", "BUY", 101.0)


def test_flip_exit_reverses_after_a_winning_trade(monkeypatch) -> None:
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 100, 90, 90)},
        "11:04": _UP,
    }
    # The reversal is one minute behind the exit: one order cannot do both.
    assert _fills(_tape(script, monkeypatch))[:3] == [
        ("10:05", "SELL", 100.0), ("11:05", "BUY", 90.0), ("11:06", "BUY", 90.0),
    ]


def test_no_reversal_after_a_loss_unless_flip(monkeypatch) -> None:
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 101, 100, 101)},
        "11:04": _UP,
    }
    tape = _tape(script, monkeypatch)
    assert _fills(tape) == [("10:05", "SELL", 100.0), ("11:05", "BUY", 101.0)]
    assert _fills(tape, flip=True)[2] == ("11:06", "BUY", 101.0)


def test_no_reversal_once_entries_have_ended(monkeypatch) -> None:
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 100, 90, 90)},
        "14:04": _UP,
    }
    assert len(_fills(_tape(script, monkeypatch))) == 2


def _losing_flips(count: int) -> Script:
    """Alternating flips ten minutes apart; every trade loses its costs."""
    labels = [(datetime(2026, 1, 1, 10, 4) + timedelta(minutes=10 * i)) for i in range(count)]
    return {t.strftime("%H:%M"): (_UP if i % 2 else _DOWN) for i, t in enumerate(labels)}


def test_trade_caps(monkeypatch) -> None:
    # A losing flip exit does not reverse, so every second flip opens a trade.
    tape = _tape(_losing_flips(12), monkeypatch)
    assert len(_fills(tape)) == 3 * 2
    assert len(_fills(tape, max_trades=1)) == 2
    assert len(_fills(tape, max_trades=5)) == 5 * 2


def test_daily_loss_limit_stops_new_entries(monkeypatch) -> None:
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 106, 100, 106)},
        "11:04": _UP,
        "12:04": _DOWN,
    }
    tape = _tape(script, monkeypatch)
    assert len(_fills(tape)) == 2  # lost 6% of 95% of the capital
    assert len(_fills(tape, max_daily_loss_pct=0.10)) == 4


def test_future_bars_do_not_change_past_fills(monkeypatch) -> None:
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 100, 90, 90)},
        "11:04": _UP,
        "12:04": _DOWN,
    }
    whole = _fills(_tape(script, monkeypatch))
    for minutes in (100, 112, 170, 300):
        cut = (_DAY + timedelta(minutes=minutes)).strftime("%H:%M")
        assert _fills(_tape(script, monkeypatch, minutes)) == [f for f in whole if f[0] < cut]


@pytest.mark.parametrize(("bar", "exit_price"), [
    ((100, 100, 97, 98), 98.0),  # short from 100: target 2% below
    ((100, 103, 100, 100), 103.0),  # stop 1% above; the bar printed through it
])
def test_stop_and_target_close_a_short(bar, exit_price, monkeypatch) -> None:
    script = {"10:04": _DOWN, "10:09": {"bar": bar}}
    fills = _fills(_tape(script, monkeypatch), "stress", stop_pct=1.0, target_pct=2.0)
    assert fills == [("10:05", "SELL", 100.0), ("10:05", "BUY", exit_price)]


def test_rejects_bars_it_cannot_read() -> None:
    from dataclasses import replace

    strategy = module.HalfTrendMomentumStrategy("ht", _INSTRUMENT)
    with pytest.raises(ValueError, match="1-minute"):
        strategy.on_bar(None, replace(_minute(_DAY, 1, 1, 1, 1), timeframe=Timeframe.M5))


@pytest.mark.parametrize("params", [
    {"capital_per_stock": 0}, {"size_pct": 0}, {"size_pct": 1.5},
    {"max_trades": 0}, {"max_daily_loss_pct": 0}, {"entry_start": "late"},
    {"stop_pct": 1.0}, {"target_pct": 1.0},
    {"stop_pct": 0, "target_pct": 1}, {"stop_pct": 1, "target_pct": 100},
])
def test_rejects_bad_parameters(params) -> None:
    with pytest.raises(ValueError):
        module.HalfTrendMomentumStrategy("ht", _INSTRUMENT, **params)


@pytest.mark.parametrize("seed", range(20))
def test_halftrend_matches_the_native_indicator(seed) -> None:
    rng, close, bars = Random(seed), 20_000, []
    for _ in range(1500):
        opened, close = close, close + rng.randint(-60, 60)
        bars.append({
            "open": float(opened),
            "high": float(max(opened, close) + rng.randint(0, 30)),
            "low": float(min(opened, close) - rng.randint(0, 30)),
            "close": float(close),
            "volume": 0.0,
        })
    native = native_halftrend(bars)
    assert module.halftrend(bars) == {"up": native["up"], "down": native["down"]}
    assert None in native["up"] and None in native["down"]


def test_reversals_obey_the_trade_cap(monkeypatch) -> None:
    # Winning flips reverse; each reversal still counts against the cap.
    script = {
        "10:04": _DOWN,
        "10:34": {"bar": (100, 100, 90, 90)},
        "11:04": _UP,
        "11:34": {"bar": (90, 100, 90, 100)},
        "12:04": _DOWN,
        "12:34": {"bar": (100, 100, 90, 90)},
        "13:04": _UP,
    }
    tape = _tape(script, monkeypatch)
    uncapped = len(_fills(tape, max_trades=50))
    assert uncapped > 2
    assert len(_fills(tape, max_trades=1)) == 2
