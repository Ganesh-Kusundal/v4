from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from tradex_domain import OrderSide
from tradex_domain.rule_set import RuleSet
from tradex_strategy.core.rule_gate import RuleGate, SkippedSetup
from tradex_strategy.core.signal_builder import build_signal

INSTRUMENT = SimpleNamespace(instrument_id="NSE:TEST")
D1, D2, D3 = date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28)
WIDE = ("09:15", "15:00")


def _v(x):
    return SimpleNamespace(value=Decimal(str(x)))


def _bar(day, hh, mm, close=100, *, open=None, high=None, low=None, volume=100):
    close = Decimal(str(close))
    return SimpleNamespace(
        timestamp=datetime(day.year, day.month, day.day, hh, mm),
        instrument=INSTRUMENT,
        ohlc=SimpleNamespace(
            open=_v(close if open is None else open),
            high=_v(close if high is None else high),
            low=_v(close if low is None else low),
            close=_v(close),
        ),
        volume=_v(volume),
    )


def _ctx(bar, qty=0, analytics=None):
    position = SimpleNamespace(instrument=INSTRUMENT, quantity=_v(qty)) if qty else None
    return SimpleNamespace(timestamp=bar.timestamp, position=position, analytics=analytics)


def _fill(side, price):
    return SimpleNamespace(instrument=INSTRUMENT, side=side, quantity=_v(10), price=_v(price))


class _Inner:
    """Emits the scripted side on the scripted timestamps, nothing otherwise."""

    strategy_id = "inner"

    def __init__(self, script):
        self.script = script
        self.bars = 0

    def on_bar(self, context, candle):
        self.bars += 1
        side = self.script.get(candle.timestamp)
        return None if side is None else build_signal(INSTRUMENT, side, "enter", candle.timestamp)

    def on_fill(self, context, fill):
        pass


def _gate(script, **switches):
    switches.setdefault("entry_window", WIDE)
    return RuleGate(_Inner(script), RuleSet("sma_cross", {}, **switches))


def _run(gate, bars, qty=0, analytics=None):
    return [gate.on_bar(_ctx(b, qty, analytics), b) for b in bars]


def _at(day, hh, mm):
    return datetime(day.year, day.month, day.day, hh, mm)


BUY, SELL = OrderSide.BUY, OrderSide.SELL


def test_gate_with_everything_off_emits_exactly_the_inner_signals():
    bars = [_bar(D1, 9, 15 + i) for i in range(4)]
    script = {bars[0].timestamp: BUY, bars[2].timestamp: SELL, bars[3].timestamp: BUY}
    out = _run(_gate(script), bars)
    assert [s is not None for s in out] == [True, False, True, True]
    assert [s.direction for s in out if s] == [BUY, SELL, BUY]


def test_side_long_blocks_short_entries_and_records_reason_side():
    bars = [_bar(D1, 9, 30), _bar(D1, 9, 31)]
    gate = _gate({bars[0].timestamp: SELL, bars[1].timestamp: BUY}, side="long")
    out = _run(gate, bars)
    assert out[0] is None and out[1] is not None
    assert gate.skipped == [SkippedSetup("NSE:TEST", bars[0].timestamp, -1, "side")]


def test_first_blocking_field_is_the_one_recorded():
    # blocked by side AND entry_window: one record, reason = side (earlier in order).
    bar = _bar(D1, 14, 50)
    gate = _gate({bar.timestamp: SELL}, side="long", entry_window=("09:20", "14:45"))
    assert gate.on_bar(_ctx(bar), bar) is None
    assert [s.reason for s in gate.skipped] == ["side"]


def test_vwap_side_with_blocks_a_long_below_session_vwap():
    # equal to the VWAP (one flat bar) -> blocked; above -> allowed; below -> blocked.
    first = _bar(D1, 9, 15, 100)
    rich = _bar(D1, 9, 16, 110, volume=300)  # VWAP now ~107.5
    below = _bar(D1, 9, 17, 100)
    above = _bar(D1, 9, 18, 120)
    short_ok = _bar(D1, 9, 19, 90)
    gate = _gate(
        {
            first.timestamp: BUY,
            below.timestamp: BUY,
            above.timestamp: BUY,
            short_ok.timestamp: SELL,
        },
        vwap_side="with",
    )
    out = _run(gate, [first, rich, below, above, short_ok])
    assert [s is not None for s in out] == [False, False, False, True, True]
    assert [s.reason for s in gate.skipped] == ["vwap_side", "vwap_side"]


def test_vwap_uses_only_bars_up_to_the_signal_bar():
    prefix = [_bar(D1, 9, 15, 100), _bar(D1, 9, 16, 105), _bar(D1, 9, 17, 103)]
    script = {b.timestamp: BUY for b in prefix}
    runs = []
    for later_close in (50, 500):  # different futures
        gate = _gate(script, vwap_side="with")
        later = [_bar(D1, 9, 18, later_close, volume=10_000)]
        out = _run(gate, prefix + later)
        runs.append(([s is not None for s in out[:3]], list(gate.skipped)))
    assert runs[0] == runs[1]
    assert not all(runs[0][0])  # the prefix does exercise the gate


def test_entry_window_blocks_an_entry_at_14_50_and_allows_an_exit_then():
    edge = _bar(D1, 14, 45)
    late = _bar(D1, 14, 50)
    gate = _gate({edge.timestamp: BUY, late.timestamp: BUY}, entry_window=("09:20", "14:45"))
    assert gate.on_bar(_ctx(edge), edge) is not None  # end is inclusive
    assert gate.on_bar(_ctx(late), late) is None
    assert gate.skipped[-1].reason == "entry_window"
    # same time, but the signal closes an open long: exits are never blocked.
    exit_gate = _gate({late.timestamp: SELL}, entry_window=("09:20", "14:45"))
    assert exit_gate.on_bar(_ctx(late, qty=10), late) is not None
    assert exit_gate.skipped == []


def test_gap_max_pct_skips_the_symbol_for_that_day_only():
    d1 = [_bar(D1, 9, 15, 100), _bar(D1, 9, 16, 100)]  # no previous session: no gap
    d2 = [_bar(D2, 9, 15, 100, open=110), _bar(D2, 9, 16, 100)]  # +10% gap
    d3 = [_bar(D3, 9, 15, 100, open=100.5), _bar(D3, 9, 16, 100)]  # 0.5% gap
    bars = d1 + d2 + d3
    gate = _gate({b.timestamp: BUY for b in bars}, gap_max_pct=5)
    out = _run(gate, bars)
    assert [s is not None for s in out] == [True, True, False, False, True, True]
    assert [s.reason for s in gate.skipped] == ["gap_max_pct", "gap_max_pct"]


def test_min_rel_volume_compares_with_the_mean_of_prior_bars_only():
    bars = [_bar(D1, 9, 15 + i, volume=100) for i in range(3)]
    ok = _bar(D1, 9, 18, volume=130)  # 1.3x the prior mean; 1.21x if it counted itself
    low = _bar(D1, 9, 19, volume=50)
    gate = _gate(
        {bars[0].timestamp: BUY, ok.timestamp: BUY, low.timestamp: BUY},
        min_rel_volume="1.25",
    )
    out = _run(gate, bars + [ok, low])
    # the first bar of a session has no prior bar: ratio unknown -> blocked.
    assert [s is not None for s in out] == [False, False, False, True, False]
    assert [s.reason for s in gate.skipped] == ["min_rel_volume", "min_rel_volume"]


def test_loss_cooldown_blocks_the_next_n_bars_after_a_losing_exit():
    bars = [_bar(D1, 9, 15 + i) for i in range(5)]
    gate = _gate({b.timestamp: BUY for b in bars}, loss_cooldown_bars=2)
    gate.on_fill(_ctx(bars[0]), _fill(BUY, 100))
    gate.on_fill(_ctx(bars[0]), _fill(SELL, 90))  # round trip closed at a loss
    out = _run(gate, bars)
    assert [s is not None for s in out] == [False, False, True, True, True]
    assert [s.reason for s in gate.skipped] == ["loss_cooldown_bars"] * 2


def test_time_exit_closes_a_position_open_for_n_bars():
    bars = [_bar(D1, 9, 15 + i) for i in range(4)]
    gate = _gate({}, time_exit_bars=3)
    out = _run(gate, bars, qty=10)
    assert out[:2] == [None, None]
    assert out[2].direction == SELL and out[2].reason == "time_exit"
    assert out[2].metadata["reduce_only"] is True
    assert out[3] is not None  # retried while the position stays open


def test_regime_filter_denies_when_the_regime_is_unknown():
    class _View:
        def __init__(self, direction):
            self.direction = direction

        def indicator(self, name, **params):
            return {"direction": [self.direction]}

    bar = _bar(D1, 9, 30)
    for view, expected in ((_View(None), False), (None, False), (_View(1), True)):
        gate = _gate({bar.timestamp: BUY}, regime_filter="supertrend")
        assert (gate.on_bar(_ctx(bar, analytics=view), bar) is not None) is expected
    assert (
        _gate({bar.timestamp: SELL}, regime_filter="supertrend").on_bar(
            _ctx(bar, analytics=_View(1)), bar
        )
        is None
    )


class _Recording(_Inner):
    """Like SmaCrossStrategy: returns its signal from on_bar AND appends it to `signals`."""

    def __init__(self, script):
        super().__init__(script)
        self.signals = []

    def on_bar(self, context, candle):
        signal = super().on_bar(context, candle)
        if signal is not None:
            self.signals.append(signal)
        return signal


def test_dropped_entries_are_not_reachable_through_the_gates_signals():
    # The backtest recording bridge turns any unclaimed entry in `strategy.signals`
    # into an order, so a dropped entry must not be visible there.
    bars = [_bar(D1, 9, 30), _bar(D1, 9, 31)]
    gate = RuleGate(
        _Recording({bars[0].timestamp: SELL, bars[1].timestamp: BUY}),
        RuleSet("sma_cross", {}, side="long", entry_window=WIDE),
    )
    out = _run(gate, bars)
    assert out[0] is None and out[1] is not None
    assert gate.signals == [out[1]]  # the allowed entry once, the dropped one never
    assert [s.reason for s in gate.skipped] == ["side"]


class _Hooked(_Inner):
    """An inner strategy that wants to hear about the entries the gate drops."""

    def __init__(self, script):
        super().__init__(script)
        self.emitted, self.dropped = [], []

    def on_bar(self, context, candle):
        signal = super().on_bar(context, candle)
        if signal is not None:
            self.emitted.append(signal)
        return signal

    def on_signal_dropped(self, signal):
        self.dropped.append(signal)


def test_a_dropped_entry_is_reported_to_the_inner_strategy_once():
    bars = [_bar(D1, 9, 30), _bar(D1, 9, 31)]
    inner = _Hooked({bars[0].timestamp: SELL, bars[1].timestamp: BUY})
    out = _run(RuleGate(inner, RuleSet("sma_cross", {}, side="long", entry_window=WIDE)), bars)
    assert out[0] is None and out[1] is not None
    assert len(inner.dropped) == 1 and inner.dropped[0] is inner.emitted[0]


def test_allowed_entries_and_exits_are_not_reported():
    bars = [_bar(D1, 9, 30), _bar(D1, 9, 31)]
    inner = _Hooked({bars[0].timestamp: BUY, bars[1].timestamp: SELL})
    gate = RuleGate(inner, RuleSet("sma_cross", {}, side="long", entry_window=WIDE))
    assert gate.on_bar(_ctx(bars[0]), bars[0]) is not None  # allowed entry
    assert gate.on_bar(_ctx(bars[1], qty=10), bars[1]) is not None  # exit of the long
    assert inner.dropped == []


def test_an_inner_without_the_hook_is_dropped_from_as_before():
    bars = [_bar(D1, 9, 30)]
    gate = _gate({bars[0].timestamp: SELL}, side="long")
    assert _run(gate, bars) == [None]
    assert [s.reason for s in gate.skipped] == ["side"]


def test_entry_window_is_skipped_for_daily_bars():
    from tradex_domain import Timeframe

    d1_bar = _bar(D1, 0, 0)
    d1_bar.timeframe = Timeframe.D1
    gate = _gate({d1_bar.timestamp: BUY}, entry_window=("09:20", "14:45"))
    assert _run(gate, [d1_bar])[0] is not None
    assert gate.skipped == []


def test_rule_gate_blocks_pre_scan_and_non_watchlist_entries_but_allows_exits():
    from datetime import time

    pre_scan = _bar(D1, 9, 45)
    after_scan = _bar(D1, 9, 50)
    script = {pre_scan.timestamp: BUY, after_scan.timestamp: BUY}

    gate = RuleGate(
        _Inner(script),
        RuleSet("sma_cross", {}, entry_window=WIDE),
        watchlist=lambda _day: frozenset({"NSE:OTHER"}),
        scan_time=time(9, 45),
    )
    assert gate.on_bar(_ctx(pre_scan), pre_scan) is None
    assert gate.on_bar(_ctx(after_scan), after_scan) is None
    assert [s.reason for s in gate.skipped] == ["pre_scan", "not_in_watchlist"]

    # Exits (both opposing open position and reduce_only) are never blocked.
    exit_gate = RuleGate(
        _Inner({after_scan.timestamp: SELL}),
        RuleSet("sma_cross", {}, entry_window=WIDE),
        watchlist=lambda _day: frozenset({"NSE:OTHER"}),
        scan_time=time(9, 45),
    )
    assert exit_gate.on_bar(_ctx(after_scan, qty=10), after_scan) is not None
    assert exit_gate.skipped == []

    # Symbol in watchlist after scan_time is allowed.
    allowed_gate = RuleGate(
        _Inner({after_scan.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE),
        watchlist=lambda _day: frozenset({"NSE:TEST"}),
        scan_time=time(9, 45),
    )
    assert allowed_gate.on_bar(_ctx(after_scan), after_scan) is not None
    assert allowed_gate.skipped == []


def test_rule_gate_blocks_when_watchlist_returns_none_for_date():
    from datetime import time

    bar = _bar(D1, 9, 50)
    gate = RuleGate(
        _Inner({bar.timestamp: BUY}),
        RuleSet("sma_cross", {}, entry_window=WIDE),
        watchlist=lambda _day: None,
        scan_time=time(9, 45),
    )
    assert gate.on_bar(_ctx(bar), bar) is None
    assert [s.reason for s in gate.skipped] == ["not_in_watchlist"]
