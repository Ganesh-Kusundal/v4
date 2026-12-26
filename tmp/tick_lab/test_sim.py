from datetime import date

import pandas as pd

import sim

DAY = date(2026, 6, 23)


def test_bar_ticks_keep_ohlc():
    px = [p for _, p in sim.bar_ticks(0, 10, 12, 9, 11)]
    assert (px[0], px[-1], max(px), min(px)) == (10, 11, 12, 9)


def test_5m_bars_are_labelled_by_their_last_minute():
    # the feed loop relies on this: a bar is fed only once a later minute arrives
    m1 = sim.load_1m("PPLPHARMA", DAY)
    b5 = sim.resample_ohlcv(m1, "5min")
    lab = b5.index[-3]
    assert b5.loc[lab, "Close"] == m1.loc[lab, "Close"]
    assert b5.loc[lab, "Open"] == m1.loc[lab - pd.Timedelta(minutes=4), "Open"]


def test_fills_are_traded_prices_and_stops_are_respected():
    m1 = sim.load_1m("PPLPHARMA", DAY)
    r = sim.simulate("PPLPHARMA", DAY)
    assert r["fills"] and r == sim.simulate("PPLPHARMA", DAY)  # deterministic
    assert r["check"]["mismatches"] == [] and r["check"]["pnl_gap"] == 0
    for f in r["fills"]:
        ts = pd.Timestamp(f["t"], unit="s").floor("min")
        if ts not in m1.index:      # end-of-day exit after the last bar; prices are rounded to the 0.05 tick
            assert f["reason"] == "eod"
            continue
        bar = m1.loc[ts]
        assert bar.Low - 0.051 <= f["px"] <= bar.High + 0.051, f
        if f["reason"] == "entry":
            assert abs(f["px"] - bar.Open) < 0.051, f   # next tick after the 5m close
            opened = f["t"]
        if f["reason"] == "trail":
            assert f["t"] > opened, f                   # never stopped out on the entry tick


def test_no_stop_mode_has_no_stop_exits():
    r = sim.simulate("PPLPHARMA", DAY, stop="none")
    assert all(f["reason"] != "trail" for f in r["fills"])


def test_check_flags_a_fill_that_is_not_on_the_tape():
    ticks = sim.bar_ticks(600, 10, 12, 9, 11)
    fill = {"t": 600, "px": 13.0, "reason": "entry", "side": "buy", "action": "Buy", "dpnl": 0.0}
    assert len(sim.check([fill], ticks, 0.0)["mismatches"]) == 1


def test_costs_and_slippage_reduce_pnl_and_are_restored():
    import broker.charges as ch
    before = dict(ch.RATES)
    base = sim.simulate("PPLPHARMA", DAY)
    free = sim.simulate("PPLPHARMA", DAY, costs={k: 0.0 for k in sim.DEFAULT_COSTS})
    slip = sim.simulate("PPLPHARMA", DAY, costs={"slippage_bps": 5.0})
    assert slip["check"]["mismatches"] == []            # fills still sit on the tape, after slippage
    assert ch.RATES == before                           # one run's costs do not leak into the next
    gross = lambda r: sum((1 if f["side"] == "sell" else -1) * f["px"] * f["qty"] for f in r["fills"])
    assert abs(free["pnl"] - gross(free)) < 0.05        # with no costs, P&L is price difference x quantity
    assert free["pnl"] > base["pnl"]
    assert slip["fills"][0]["px"] != base["fills"][0]["px"]


def test_capital_after_a_short_moves_with_its_pnl():
    r = sim.simulate("MMTC", date(2026, 12, 24))        # trades: long, short, short
    cash = sim.CAPITAL / 3 * 5.0
    for f in r["fills"]:
        if f["reason"] == "entry":
            assert f["qty"] == int(cash * 0.95 / f["px"]), f
        cash += f["dpnl"]


def test_bar_mode_exits_only_when_a_5m_bar_completes():
    r = sim.simulate("PPLPHARMA", DAY, stop="bar", mult=0.3)
    stops = [f for f in r["fills"] if f["reason"] == "trail"]
    assert stops, "this day has stop exits at 0.3 x ATR"
    assert all(f["t"] % 300 == 0 for f in stops)   # first tick after a completed bar
    assert not r["check"]["mismatches"] and abs(r["check"]["pnl_gap"]) < 1


def test_flip_reverses_after_a_losing_signal_exit():
    # SJVN 22 Dec, no stop: the 12:05 short is closed at a loss by the 12:50 buy signal
    day = date(2026, 12, 22)
    plain = sim.simulate("SJVN", day, stop="none")["fills"]
    flip = sim.simulate("SJVN", day, stop="none", flip=True)
    at = lambda fs, t: [f["action"] for f in fs if pd.Timestamp(f["t"], unit="s").strftime("%H:%M") == t]
    assert at(plain, "12:50") == ["Cover"] and at(flip["fills"], "12:50") == ["Cover", "Buy"]
    assert flip["check"]["mismatches"] == [] and flip["check"]["pnl_gap"] == 0


def test_max_trades_replaces_the_v2_caps():
    """Default is v2's 4 (3 after a loss); a number lifts or tightens both."""
    from datetime import date
    n = lambda **k: sim.simulate("MMTC", date(2026, 12, 24), stop="tick", mult=0.3, flip=True, **k)["n_trades"]
    base, one, many = n(), n(max_trades=1), n(max_trades=20)
    assert one == 1 and base <= 4 and many > base
