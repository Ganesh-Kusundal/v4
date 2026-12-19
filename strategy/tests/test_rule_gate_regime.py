from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from tradex_domain import OrderSide
from tradex_domain.regime import MarketRegimePoint
from tradex_domain.rule_set import RuleSet
from tradex_strategy.core.rule_gate import RuleGate
from tradex_strategy.core.signal_builder import build_signal

INSTRUMENT = SimpleNamespace(instrument_id="NSE:TEST")
D1 = date(2026, 9, 24)
WIDE = ("09:15", "15:00")
BUY, SELL = OrderSide.BUY, OrderSide.SELL


def _v(x):
    return SimpleNamespace(value=Decimal(str(x)))


def _bar(day: date, hh: int, mm: int, close: int = 100):
    c = Decimal(str(close))
    return SimpleNamespace(
        timestamp=datetime(day.year, day.month, day.day, hh, mm),
        instrument=INSTRUMENT,
        ohlc=SimpleNamespace(open=_v(c), high=_v(c), low=_v(c), close=_v(c)),
        volume=_v(100),
    )


def _ctx(bar, qty: int = 0):
    position = SimpleNamespace(instrument=INSTRUMENT, quantity=_v(qty)) if qty else None
    return SimpleNamespace(timestamp=bar.timestamp, position=position, analytics=None)


class _Inner:
    strategy_id = "inner"

    def __init__(self, script):
        self.script = script

    def on_bar(self, context, candle):
        side = self.script.get(candle.timestamp)
        return None if side is None else build_signal(INSTRUMENT, side, "enter", candle.timestamp)


def _regime(
    ts: datetime,
    *,
    index_trend: str | None = "up",
    vix_level: Decimal | None = Decimal("14"),
    vix_bucket: str | None = "normal",
    breadth_pct: Decimal | None = Decimal("60"),
) -> MarketRegimePoint:
    return MarketRegimePoint(
        timestamp=ts,
        index_trend=index_trend,
        vix_level=vix_level,
        vix_bucket=vix_bucket,
        breadth_pct=breadth_pct,
        source="indices",
    )


def test_rule_gate_fails_closed_when_vix_max_set_but_regime_missing():
    bar = _bar(D1, 9, 30)
    gate = RuleGate(
        _Inner({bar.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE, vix_max=Decimal("18")),
        regime_at=lambda _ts: None,
    )
    assert gate.on_bar(_ctx(bar), bar) is None
    assert [s.reason for s in gate.skipped] == ["regime_data_unavailable"]


def test_rule_gate_fails_closed_when_regime_at_not_supplied():
    bar = _bar(D1, 9, 30)
    gate = RuleGate(
        _Inner({bar.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE, index_trend_filter="with"),
    )
    assert gate.on_bar(_ctx(bar), bar) is None
    assert [s.reason for s in gate.skipped] == ["regime_data_unavailable"]


def test_rule_gate_fails_closed_when_required_metric_is_none():
    bar = _bar(D1, 9, 30)
    gate = RuleGate(
        _Inner({bar.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE, min_breadth_pct=Decimal("50")),
        regime_at=lambda ts: _regime(ts, breadth_pct=None),
    )
    assert gate.on_bar(_ctx(bar), bar) is None
    assert [s.reason for s in gate.skipped] == ["regime_data_unavailable"]


def test_rule_gate_vix_max_blocks_high_vix_and_allows_within_limit():
    b1, b2 = _bar(D1, 9, 30), _bar(D1, 9, 31)
    regimes = {
        b1.timestamp: _regime(b1.timestamp, vix_level=Decimal("20"), vix_bucket="high"),
        b2.timestamp: _regime(b2.timestamp, vix_level=Decimal("18"), vix_bucket="normal"),
    }
    gate = RuleGate(
        _Inner({b1.timestamp: BUY, b2.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE, vix_max=Decimal("18")),
        regime_at=regimes.get,
    )
    assert gate.on_bar(_ctx(b1), b1) is None
    assert gate.on_bar(_ctx(b2), b2) is not None
    assert [s.reason for s in gate.skipped] == ["vix_max"]


def test_rule_gate_index_trend_filter_with_allows_aligned_and_blocks_opposing_or_chop():
    b1, b2, b3, b4 = _bar(D1, 9, 30), _bar(D1, 9, 31), _bar(D1, 9, 32), _bar(D1, 9, 33)
    regimes = {
        b1.timestamp: _regime(b1.timestamp, index_trend="up"),
        b2.timestamp: _regime(b2.timestamp, index_trend="up"),
        b3.timestamp: _regime(b3.timestamp, index_trend="chop"),
        b4.timestamp: _regime(b4.timestamp, index_trend="down"),
    }
    gate = RuleGate(
        _Inner({b1.timestamp: BUY, b2.timestamp: SELL, b3.timestamp: BUY, b4.timestamp: SELL}),
        RuleSet("sma_cross", {}, entry_window=WIDE, index_trend_filter="with"),
        regime_at=regimes.get,
    )
    assert gate.on_bar(_ctx(b1), b1) is not None  # BUY in up
    assert gate.on_bar(_ctx(b2), b2) is None      # SELL in up -> blocked
    assert gate.on_bar(_ctx(b3), b3) is None      # BUY in chop -> blocked
    assert gate.on_bar(_ctx(b4), b4) is not None  # SELL in down
    assert [s.reason for s in gate.skipped] == ["index_trend_filter", "index_trend_filter"]


def test_rule_gate_min_breadth_pct_blocks_below_and_allows_at_or_above():
    b1, b2 = _bar(D1, 9, 30), _bar(D1, 9, 31)
    regimes = {
        b1.timestamp: _regime(b1.timestamp, breadth_pct=Decimal("44.9")),
        b2.timestamp: _regime(b2.timestamp, breadth_pct=Decimal("45")),
    }
    gate = RuleGate(
        _Inner({b1.timestamp: BUY, b2.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE, min_breadth_pct=Decimal("45")),
        regime_at=regimes.get,
    )
    assert gate.on_bar(_ctx(b1), b1) is None
    assert gate.on_bar(_ctx(b2), b2) is not None
    assert [s.reason for s in gate.skipped] == ["min_breadth_pct"]


def test_rule_gate_regime_never_blocks_exits():
    bar = _bar(D1, 9, 30)
    gate = RuleGate(
        _Inner({bar.timestamp: SELL}),
        RuleSet("sma_cross", {}, entry_window=WIDE, vix_max=Decimal("18")),
        regime_at=lambda _ts: None,
    )
    assert gate.on_bar(_ctx(bar, qty=10), bar) is not None
    assert gate.skipped == []
