"""T12: execution policy on recorded bars: gaps, dual hits, the final bar, unequal calendars.

Every case is a real SIGNATURE (and one other symbol) minute window from the
gitignored lake; the module skips where the lake is absent. Expected values
are read from the recorded bars, not typed in.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine

_LAKE = Path(__file__).resolve().parents[2] / "data/ohlcv"


def _bars(symbol: str, start: str, end: str) -> list[Candle]:
    pd = pytest.importorskip("pandas")
    path = _LAKE / f"symbol={symbol}/year=2026/month=09/data.parquet"
    if not path.exists():
        pytest.skip("recorded lake not present (data/ is gitignored)")
    df = pd.read_parquet(path)
    df["ts"] = pd.to_datetime(df["timestamp"])
    df = df[(df["ts"] >= start) & (df["ts"] <= end)].sort_values("ts")
    inst = Equity.of("NSE", symbol)
    return [
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal(str(r.open))),
                high=Price(Decimal(str(r.high))),
                low=Price(Decimal(str(r.low))),
                close=Price(Decimal(str(r.close))),
            ),
            volume=Quantity(Decimal(str(r.volume))),
            timestamp=r.ts.to_pydatetime(),
        )
        for r in df.itertuples()
    ]


class _Once:
    """One signal on the first bar of ``instrument``'s series, then nothing."""

    strategy_id = "t12"
    version = "1.0.0"

    def __init__(self, instrument: Equity, side: OrderSide, metadata: dict) -> None:
        self.instrument, self.side, self.metadata = instrument, side, metadata
        self.signals: list[Signal] = []

    def on_start(self, context: object) -> None: ...
    def on_stop(self) -> None: ...
    def on_quote(self, context: object, quote: object) -> None: ...
    def on_depth(self, context: object, depth: object) -> None: ...
    def on_fill(self, context: object, fill: object) -> None: ...
    def on_event(self, event: object) -> None: ...

    def on_bar(self, context: object, bar: Candle) -> None:
        if self.signals or bar.instrument != self.instrument:
            return
        self.signals.append(
            Signal(
                instrument=self.instrument,
                direction=self.side,
                strength=1.0,
                reason="t12",
                quantity=Quantity(Decimal("10")),
                metadata=dict(self.metadata),
                timestamp=bar.timestamp,
            )
        )


def _levels(entry: Candle, pct: str) -> dict:
    o = entry.ohlc.open.value
    p = Decimal(pct) / 100
    return {"stop_loss_price": o * (1 - p), "target_price": o * (1 + p)}


# --- a bar that gaps through the stop (2026-09-03, signal 09:20, gap bar 09:27) ----


def _gap_run(**engine_kwargs):
    bars = _bars("SIGNATURE", "2026-09-03 09:20", "2026-09-03 09:30")
    entry = bars[1]  # the signal bar is bars[0]; it fills at bars[1]'s open
    run = BacktestEngine(**engine_kwargs).run(
        _Once(bars[0].instrument, OrderSide.BUY, _levels(entry, "1")), bars
    )
    gap_bar = next(b for b in bars if b.timestamp == datetime(2026, 9, 3, 9, 27))
    return bars, run, gap_bar


def test_the_recorded_gap_bar_really_opens_through_the_stop() -> None:
    bars, _, gap_bar = _gap_run()
    stop = float(_levels(bars[1], "1")["stop_loss_price"])
    assert float(gap_bar.ohlc.open.value) < stop, "the recorded bar no longer gaps through"


def test_ohlc_policy_fills_a_gapped_stop_at_the_open_not_the_worst_print() -> None:
    _, run, gap_bar = _gap_run(execution_policy="ohlc")
    sell = next(f for f in run.fills if f["side"] == "SELL")
    assert sell["price"] == pytest.approx(float(gap_bar.ohlc.open.value))


def test_stress_policy_keeps_the_adverse_worst_print_and_says_so() -> None:
    _, run, gap_bar = _gap_run(execution_policy="stress")  # opt-in; ohlc is the default
    sell = next(f for f in run.fills if f["side"] == "SELL")
    assert sell["price"] == pytest.approx(float(gap_bar.ohlc.low.value))


def test_an_unknown_execution_policy_is_refused() -> None:
    with pytest.raises(ValueError):
        BacktestEngine(execution_policy="optimistic")


# --- the final observable bar gets ordinary protection --------------------------


def test_a_stop_pierced_on_the_final_bar_still_exits() -> None:
    bars = _bars("SIGNATURE", "2026-09-03 09:20", "2026-09-03 09:27")
    assert bars[-1].timestamp == datetime(2026, 9, 3, 9, 27)
    run = BacktestEngine().run(
        _Once(bars[0].instrument, OrderSide.BUY, _levels(bars[1], "1")), bars
    )
    assert [f["side"] for f in run.fills] == ["BUY", "SELL"]


def test_a_time_exit_with_no_later_bar_is_unresolved_not_filled() -> None:
    bars = _bars("SIGNATURE", "2026-09-03 09:20", "2026-09-03 09:22")
    run = BacktestEngine().run(
        _Once(bars[0].instrument, OrderSide.BUY, {}), bars[:2]
    )
    # the entry fills on bar 2; the run then ends: no exit evidence exists
    assert [f["side"] for f in run.fills] == ["BUY"]
    last_signal_bar = BacktestEngine().run(
        _Once(bars[0].instrument, OrderSide.BUY, {}), bars[:1]
    )
    assert last_signal_bar.fills == [] and last_signal_bar.num_unfilled == 1


# --- a bar that pierces both levels: the stop wins, and the record says so --------


def test_a_dual_hit_bar_exits_on_the_stop_and_is_flagged_ambiguous() -> None:
    bars = _bars("SIGNATURE", "2026-09-04 09:47", "2026-09-04 09:57")
    entry = bars[1]
    levels = _levels(entry, "0.3")
    last = bars[-1]
    assert float(last.ohlc.low.value) <= float(levels["stop_loss_price"])
    assert float(last.ohlc.high.value) >= float(levels["target_price"])
    run = BacktestEngine().run(_Once(bars[0].instrument, OrderSide.BUY, levels), bars)
    sell = next(f for f in run.fills if f["side"] == "SELL")
    assert sell["exit_kind"] == "stop"
    assert sell["dual_hit"] is True


def test_a_single_leg_exit_is_not_flagged_ambiguous() -> None:
    _, run, _ = _gap_run()
    sell = next(f for f in run.fills if f["side"] == "SELL")
    assert sell["exit_kind"] == "stop" and sell["dual_hit"] is False


# --- unequal calendars: events are keyed by timestamp, never by row position ------


def test_multi_symbol_events_run_in_timestamp_order_whatever_the_input_order() -> None:
    a = _bars("SIGNATURE", "2026-09-03 09:20", "2026-09-03 09:40")
    b = _bars("3MINDIA", "2026-09-03 09:20", "2026-09-03 09:40")
    b = [x for i, x in enumerate(b) if i % 3 != 1]  # B misses minutes A has
    strat = _Once(b[0].instrument, OrderSide.BUY, {})
    run = BacktestEngine().run(strat, a + b)  # symbol-concatenated, not interleaved
    buy = next(f for f in run.fills if f["side"] == "BUY")
    # B's signal bar is b[0]; the fill is B's NEXT recorded bar, not A's.
    assert buy["time"] == b[1].timestamp
    assert buy["price"] == pytest.approx(float(b[1].ohlc.open.value))
