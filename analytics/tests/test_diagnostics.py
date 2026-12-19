"""Slice diagnostics: where a run made and lost money, by market context."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_analytics.diagnostics import build_diagnostics, label_context
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.enums import OrderSide
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Money, OrderId, Price, Quantity

A = Equity.of("NSE", "AAA")
B = Equity.of("NSE", "BBB")
D1 = datetime(2026, 9, 1)
D2 = datetime(2026, 9, 2)
DIMENSIONS = ("trend", "time", "gap", "vwap", "vol")


def _at(day: datetime, hhmm: str) -> datetime:
    return day.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]))


def _bar(inst, ts, o, h=None, low=None, c=None, v=100) -> Candle:
    o = Decimal(str(o))
    h = o if h is None else Decimal(str(h))
    low = o if low is None else Decimal(str(low))
    c = o if c is None else Decimal(str(c))
    return Candle(
        instrument=inst,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=o), high=Price(value=h), low=Price(value=low), close=Price(value=c)
        ),
        volume=Quantity(value=Decimal(v)),
        timestamp=ts,
    )


def _result(fills, *, skipped=(), max_drawdown=-0.05):
    """fills: (instrument, side, qty, price, time, fee). Mirrors BacktestResult's two fill views."""
    records, objs = [], []
    for i, (inst, side, qty, price, ts, fee) in enumerate(fills):
        records.append({
            "time": ts, "instrument": str(inst.instrument_id), "side": side,
            "price": float(price), "qty": float(qty), "rejected": False,
        })
        objs.append(Fill(
            order_id=OrderId(value=f"o{i}"), instrument=inst,
            side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
            quantity=Quantity(value=Decimal(str(qty))), price=Price(value=Decimal(str(price))),
            timestamp=ts, fees=Money(Decimal(str(fee))),
        ))
    return SimpleNamespace(
        fills=records, fill_records=objs, max_drawdown=max_drawdown, skipped=list(skipped)
    )


def _scenario():
    """Two instruments, two sessions; three round trips with hand-computable P&L."""
    bars = [
        _bar(A, _at(D1, "09:15"), 100), _bar(A, _at(D1, "09:16"), 100),
        _bar(A, _at(D1, "09:17"), 100, 101, 95, 100), _bar(A, _at(D1, "09:18"), 103),
        _bar(A, _at(D2, "14:00"), 110), _bar(A, _at(D2, "14:01"), 110),
        _bar(A, _at(D2, "14:02"), 110, 114, 110, 112), _bar(A, _at(D2, "14:03"), 108),
        _bar(B, _at(D1, "09:15"), 50), _bar(B, _at(D1, "09:16"), 50),
        _bar(B, _at(D1, "09:17"), 50, 50, 46, 48), _bar(B, _at(D1, "09:18"), 48),
    ]
    bars.sort(key=lambda b: b.timestamp)
    fills = [
        (A, "BUY", 10, 100, _at(D1, "09:17"), 2),   # long: +30 gross, 2+2 fees
        (A, "SELL", 10, 103, _at(D1, "09:18"), 2),
        (A, "SELL", 5, 110, _at(D2, "14:01"), 1),   # short: 110 -> 108 = +10 gross
        (A, "BUY", 5, 108, _at(D2, "14:03"), 1),
        (B, "BUY", 20, 50, _at(D1, "09:17"), 3),    # long loses 2 x 20 = -40 gross
        (B, "SELL", 20, 48, _at(D1, "09:18"), 3),
    ]
    return bars, _result(fills)


def test_rows_of_each_dimension_sum_to_the_run_net_pnl() -> None:
    bars, result = _scenario()
    expected = (Decimal(30) - 4) + (Decimal(10) - 2) + (Decimal(-40) - 6)
    diag = build_diagnostics(result, bars)

    assert diag.scorecard["net_pnl"] == expected == Decimal(-12)
    assert diag.scorecard["round_trips"] == 3
    assert diag.scorecard["fees"] == Decimal(12)
    for dim in DIMENSIONS:
        rows = [r for r in diag.rows if r.dimension == dim]
        assert sum(r.n for r in rows) == 3
        assert sum(r.net_pnl for r in rows) == expected
        assert sum(r.fees for r in rows) == Decimal(12)


def test_label_context_buckets() -> None:
    # Day 1 closes at 100; day 2 opens at 102 (2% gap); last bar on 2x volume.
    day1 = [_bar(A, _at(D1, "09:15"), 100, v=100), _bar(A, _at(D1, "15:29"), 100, v=100)]
    day2 = [
        _bar(A, _at(D2, "09:15"), 102, 103, 101, 102, v=100),
        _bar(A, _at(D2, "09:16"), 102, 102, 102, 102, v=100),
        _bar(A, _at(D2, "09:17"), 102, 104, 102, 104, v=200),
    ]
    bars = day1 + day2
    label = label_context(bars, 4)
    assert label == {
        "trend": "chop", "time": "open", "gap": "large", "vwap": "above", "vol": "high",
    }
    # First bar of a session: no prior volume, so normal.
    assert label_context(bars, 2)["vol"] == "normal"
    assert label_context(bars, 2)["vwap"] == "below"  # close 102 == typical price 102: not above
    assert label_context(bars, 0)["gap"] == "none"  # no previous session in the bars


def test_label_context_time_trend_and_small_gap() -> None:
    closes = [100 * 1.01**i for i in range(25)]
    up = [_bar(A, _at(D1, "13:00") + timedelta(minutes=i), c) for i, c in enumerate(closes)]
    assert label_context(up, 24)["trend"] == "up"
    assert label_context(up, 24)["time"] == "mid"
    down = [_bar(A, _at(D1, "14:00") + timedelta(minutes=i), 200 - i) for i in range(25)]
    assert label_context(down, 24)["trend"] == "down"
    assert label_context(down, 24)["time"] == "close"
    # 0.5% overnight gap is small.
    small = [_bar(A, _at(D1, "15:29"), 100), _bar(A, _at(D2, "09:15"), 100.5)]
    assert label_context(small, 1)["gap"] == "small"


def test_label_context_ignores_bars_after_the_index() -> None:
    bars, _ = _scenario()
    a_bars = [b for b in bars if b.instrument == A]
    for i in range(len(a_bars)):
        full = label_context(a_bars, i)
        # Replace every later bar with a wild one: the label must not move.
        tail = [
            _bar(A, b.timestamp, 9999, 99999, 1, 1, v=10**6) for b in a_bars[i + 1:]
        ]
        assert label_context(a_bars[: i + 1] + tail, i) == full == label_context(a_bars[: i + 1], i)


def test_round_trip_is_labelled_at_the_bar_before_its_entry_fill() -> None:
    # B's long enters at 09:17 on the bar whose close is 48; the signal bar is 09:16 (close 50).
    # Day-2 only bar for A has volume 200 at the entry minute; the label must not see it.
    bars = [
        _bar(A, _at(D1, "09:15"), 100, v=100),
        _bar(A, _at(D1, "09:16"), 100, v=100),
        _bar(A, _at(D1, "09:17"), 100, 100, 100, 100, v=900),  # entry bar: huge volume
        _bar(A, _at(D1, "09:18"), 101, v=100),
    ]
    fills = [
        (A, "BUY", 1, 100, _at(D1, "09:17"), 0),
        (A, "SELL", 1, 101, _at(D1, "09:18"), 0),
    ]
    diag = build_diagnostics(_result(fills), bars)
    vol = {r.bucket for r in diag.rows if r.dimension == "vol"}
    assert vol == {"normal"}  # signal bar 09:16: volume 100 vs prior mean 100


def test_a_bucket_with_no_trades_is_absent_not_zero() -> None:
    bars, result = _scenario()
    diag = build_diagnostics(result, bars)
    buckets = {(r.dimension, r.bucket) for r in diag.rows}
    assert ("gap", "none") in buckets
    assert all(r.n > 0 for r in diag.rows)
    assert ("time", "mid") not in buckets
    assert ("gap", "small") not in buckets
    assert ("trend", "up") not in buckets


def test_avg_win_is_none_when_a_bucket_has_no_wins() -> None:
    bars, _ = _scenario()
    loser_only = build_diagnostics(
        _result([
            (B, "BUY", 20, 50, _at(D1, "09:17"), 3), (B, "SELL", 20, 48, _at(D1, "09:18"), 3),
        ]),
        [b for b in bars if b.instrument == B],
    )
    assert loser_only.rows
    for r in loser_only.rows:
        assert r.wins == 0 and r.avg_win is None
        assert r.avg_loss == Decimal(-46)
        assert r.net_pnl == Decimal(-46)
    assert loser_only.scorecard["profit_factor"] == 0.0  # None is only for no losses
    assert loser_only.scorecard["win_rate"] == 0.0


def test_worst_mae_is_the_largest_adverse_move_between_entry_and_exit() -> None:
    bars, result = _scenario()
    diag = build_diagnostics(result, bars)
    # Trips: A long (entry 100, lowest low 95 on 09:17 -> 5 x 10 = 50), A short (entry 110, highest
    # high 114 on 14:02 -> 4 x 5 = 20), B long (entry 50, lowest low 46 -> 4 x 20 = 80).
    for dim in DIMENSIONS:
        rows = [r for r in diag.rows if r.dimension == dim]
        assert max(r.worst_mae for r in rows) == Decimal(80)
    by = {(r.dimension, r.bucket): r for r in diag.rows}
    assert by[("time", "close")].worst_mae == Decimal(20)  # only the short, labelled at 14:00


def test_scorecard_round_trips_counts_round_trips_not_fills() -> None:
    bars, result = _scenario()
    result.metrics = SimpleNamespace(num_trades=6)
    diag = build_diagnostics(result, bars)
    assert len(result.fills) == 6
    assert diag.scorecard["round_trips"] == 3
    assert diag.scorecard["win_rate"] == 2 / 3
    assert diag.scorecard["expectancy"] == Decimal(-12) / 3
    # winners 26 + 8 = 34 over losers 46
    assert diag.scorecard["profit_factor"] == 34 / 46
    assert diag.scorecard["max_drawdown_pct"] == -5.0


def test_empty_result_gives_empty_rows_and_null_ratios() -> None:
    result = _result([], skipped=[
        SimpleNamespace(instrument_id="x", time=D1, direction="long", reason="trend"),
        SimpleNamespace(instrument_id="y", time=D1, direction="long", reason="trend"),
        SimpleNamespace(instrument_id="y", time=D1, direction="short", reason="time"),
    ])
    diag = build_diagnostics(result, [])
    assert diag.rows == ()
    card = diag.scorecard
    assert card["round_trips"] == 0 and card["net_pnl"] == Decimal(0) and card["fees"] == Decimal(0)
    assert card["win_rate"] is None and card["expectancy"] is None and card["profit_factor"] is None
    assert diag.skipped_by_reason == {"trend": 2, "time": 1}


def test_to_dict_is_json_serialisable() -> None:
    bars, result = _scenario()
    payload = build_diagnostics(result, bars).to_dict()
    text = json.dumps(payload)
    assert set(payload) == {"rows", "scorecard", "skipped_by_reason"}
    assert json.loads(text)["scorecard"]["net_pnl"] == -12.0
    assert payload["rows"][0]["dimension"] in DIMENSIONS


def test_fees_follow_the_fill_not_the_time_window() -> None:
    # An exit and a re-entry share 14:00: the re-entry's fee belongs to the second trip.
    bars = [
        _bar(A, _at(D1, hhmm), 100)
        for hhmm in ("09:15", "09:16", "09:17", "13:59", "14:00", "14:05")
    ]
    fills = [
        (A, "BUY", 10, 100, _at(D1, "09:17"), 2),
        (A, "SELL", 10, 103, _at(D1, "14:00"), 2),
        (A, "BUY", 10, 103, _at(D1, "14:00"), 2),
        (A, "SELL", 10, 104, _at(D1, "14:05"), 2),
    ]
    diag = build_diagnostics(_result(fills), bars)
    by = {(r.dimension, r.bucket): r for r in diag.rows}
    assert (by[("time", "open")].fees, by[("time", "open")].net_pnl) == (Decimal(4), Decimal(26))
    assert (by[("time", "mid")].fees, by[("time", "mid")].net_pnl) == (Decimal(4), Decimal(6))


def test_a_reversing_fill_splits_its_fee_by_quantity() -> None:
    # One SELL of 15 closes a long of 10 and opens a short of 5: fee 3 splits 2 and 1.
    bars = [
        _bar(A, _at(D1, hhmm), 100)
        for hhmm in ("09:15", "09:16", "09:17", "13:59", "14:00", "14:05")
    ]
    fills = [
        (A, "BUY", 10, 100, _at(D1, "09:17"), 1),
        (A, "SELL", 15, 103, _at(D1, "14:00"), 3),
        (A, "BUY", 5, 101, _at(D1, "14:05"), 1),
    ]
    by = {(r.dimension, r.bucket): r for r in build_diagnostics(_result(fills), bars).rows}
    assert (by[("time", "open")].fees, by[("time", "open")].net_pnl) == (Decimal(3), Decimal(27))
    assert (by[("time", "mid")].fees, by[("time", "mid")].net_pnl) == (Decimal(2), Decimal(8))


def test_a_trip_outside_the_supplied_bars_names_the_instrument() -> None:
    bars = [_bar(A, _at(D1, "09:15"), 100)]
    fills = [
        (A, "BUY", 1, 100, _at(D2, "09:17"), 0),
        (A, "SELL", 1, 101, _at(D2, "09:18"), 0),
    ]
    with pytest.raises(ValueError, match="AAA"):
        build_diagnostics(_result(fills), bars)


def test_build_diagnostics_emits_exit_reason_symbol_and_vix_regime() -> None:
    from tradex_domain.regime import MarketRegimePoint

    bars, result = _scenario()
    fake_regime = lambda ts: MarketRegimePoint(
        timestamp=ts,
        index_trend="up" if ts.date() == D1.date() else "down",
        vix_level=Decimal("12") if ts.date() == D1.date() else Decimal("20"),
        vix_bucket="low" if ts.date() == D1.date() else "high",
        breadth_pct=Decimal("65"),
        source="indices",
    )
    diag = build_diagnostics(result, bars, regime_at=fake_regime)
    dims = {r.dimension for r in diag.rows}
    assert {"exit_reason", "symbol", "vix_regime", "index_trend"} <= dims
    vix_buckets = {r.bucket for r in diag.rows if r.dimension == "vix_regime"}
    assert vix_buckets == {"low", "high"}
    trend_buckets = {r.bucket for r in diag.rows if r.dimension == "index_trend"}
    assert trend_buckets == {"up", "down"}


def test_build_diagnostics_normalizes_exit_reasons() -> None:
    bars = [
        _bar(A, _at(D1, "09:15"), 100),
        _bar(A, _at(D1, "09:16"), 100),
        _bar(A, _at(D1, "09:17"), 100),
        _bar(A, _at(D1, "09:18"), 100),
        _bar(A, _at(D1, "09:19"), 100),
        _bar(A, _at(D1, "09:20"), 100),
        _bar(A, _at(D1, "09:21"), 100),
        _bar(A, _at(D1, "09:22"), 100),
        _bar(A, _at(D1, "09:23"), 100),
        _bar(A, _at(D1, "09:24"), 100),
    ]
    fills = [
        (A, "BUY", 10, 100, _at(D1, "09:15"), 0),
        (A, "SELL", 10, 99, _at(D1, "09:16"), 0),
        (A, "BUY", 10, 100, _at(D1, "09:17"), 0),
        (A, "SELL", 10, 102, _at(D1, "09:18"), 0),
        (A, "BUY", 10, 100, _at(D1, "09:19"), 0),
        (A, "SELL", 10, 101, _at(D1, "09:20"), 0),
        (A, "BUY", 10, 100, _at(D1, "09:21"), 0),
        (A, "SELL", 10, 100, _at(D1, "09:22"), 0),
        (A, "BUY", 10, 100, _at(D1, "09:23"), 0),
        (A, "SELL", 10, 103, _at(D1, "09:24"), 0),
    ]
    res = _result(fills)
    res.fills[1]["exit_kind"] = "stop"
    res.fills[3]["exit_kind"] = "target"
    res.fills[5]["reason"] = "square_off"
    res.fills[7]["reason"] = "time_exit"
    # res.fills[9] has neither -> "signal"
    diag = build_diagnostics(res, bars)
    by_reason = {r.bucket: r for r in diag.rows if r.dimension == "exit_reason"}
    assert set(by_reason) == {"stop_loss", "target", "square_off", "time_exit", "signal"}


def test_build_diagnostics_caps_symbol_rows_to_10_worst_and_best() -> None:
    instruments = [Equity.of("NSE", f"S{i:02d}") for i in range(12)]
    bars = []
    fills = []
    for i, inst in enumerate(instruments):
        bars.append(_bar(inst, _at(D1, "09:15"), 100))
        bars.append(_bar(inst, _at(D1, "09:16"), 100 + i - 5))
        fills.append((inst, "BUY", 1, 100, _at(D1, "09:15"), 0))
        fills.append((inst, "SELL", 1, 100 + i - 5, _at(D1, "09:16"), 0))
    diag = build_diagnostics(_result(fills), bars)
    sym_rows = [r for r in diag.rows if r.dimension == "symbol"]
    assert len(sym_rows) == 10
    buckets = {r.bucket for r in sym_rows}
    # 5 worst: S00..S04 (-5..-1), 5 best: S07..S11 (+2..+6); S05, S06 omitted
    assert buckets == {f"NSE:S{i:02d}" for i in (*range(5), *range(7, 12))}


def test_build_diagnostics_emits_selector_rank_when_watchlists_supplied() -> None:
    from tradex_domain.selector import DailyWatchlist

    bars, result = _scenario()
    watchlists = {
        D1.date(): DailyWatchlist(
            day=D1.date(),
            scan_time="09:20",
            picks=("NSE:AAA", "NSE:BBB"),
            scores={"NSE:AAA": Decimal("2"), "NSE:BBB": Decimal("1")},
        ),
        D2.date(): DailyWatchlist(
            day=D2.date(),
            scan_time="09:20",
            picks=("NSE:OTHER",),
            scores={"NSE:OTHER": Decimal("1")},
        ),
    }
    diag = build_diagnostics(result, bars, watchlists=watchlists)
    rank_rows = {r.bucket: r for r in diag.rows if r.dimension == "selector_rank"}
    assert set(rank_rows) == {"rank_1", "rank_2", "unranked"}
    assert sum(r.n for r in rank_rows.values()) == 3

