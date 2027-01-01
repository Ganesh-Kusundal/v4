"""Tick lab's day run, service and route, on a small synthetic lake."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_domain.instruments import Equity
from tradex_interfaces.routes.ticklab import router
from tradex_runtime.ticklab_day import DayRunRefusedError, list_days, run_day
from trading.tests.wave_tape import wave_sessions

#: 12 weekdays from Tuesday 2026-09-22 (the wave repeats, one session a day).
SESSIONS = [d.date() for d in pd.bdate_range("2026-09-22", periods=12)]
DAY = SESSIONS[-1]
#: Scale of each symbol's morning move, so the ranking is known.
STOCKS = {"AAA": 1.0, "BBB": 0.6, "CCC": 0.3}


def _frame(symbol: str, scale: float, *, last_minutes: int = 375) -> pd.DataFrame:
    rows = []
    for i, c in enumerate(wave_sessions(Equity.of("NSE", symbol), days=len(SESSIONS))):
        session, minute = divmod(i, 375)
        if session == len(SESSIONS) - 1 and minute >= last_minutes:
            break
        stamp = datetime.combine(SESSIONS[session], c.timestamp.time())
        ohlc = [
            round(1000 + (float(p.value) - 1000) * scale, 2)
            for p in (c.ohlc.open, c.ohlc.high, c.ohlc.low, c.ohlc.close)
        ]
        rows.append((symbol, "NSE", "equity", "1m", stamp, *ohlc, 10_000))
    names = "symbol exchange kind timeframe timestamp open high low close volume"
    return pd.DataFrame(rows, columns=names.split())


def _seed(root: Path, stocks: dict[str, float] = STOCKS, **kwargs: int) -> None:
    for symbol, scale in stocks.items():
        frame = _frame(symbol, scale, **kwargs)
        for (year, month), part in frame.groupby(
            [frame.timestamp.dt.year, frame.timestamp.dt.month]
        ):
            out = root / "ohlcv" / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}"
            out.mkdir(parents=True)
            part.to_parquet(out / "data.parquet", index=False)


@pytest.fixture
def lake(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    return tmp_path


def test_day_run_picks_trades_and_adds_up(lake):
    _seed(lake)
    result = run_day(DAY, top_k=2, capital=200_000)

    assert [p["symbol"] for p in result["picks"]] == ["AAA", "BBB"]
    assert result["candidates"] == 3
    assert result["capital_per_stock"] == 100_000
    for pick in result["picks"]:
        assert pick["trades"] > 0
        assert pick["rejected"] == []
        assert {f["time"].date() for f in pick["fills"]} == {DAY}
        assert min(f["time"].time() for f in pick["fills"]).isoformat() >= "09:50"
        signed = [f["qty"] if f["side"] == "BUY" else -f["qty"] for f in pick["fills"]]
        assert sum(signed) == 0
        cash = sum(-q * f["price"] - f["fee"] for q, f in zip(signed, pick["fills"], strict=True))
        assert pick["pnl"] == pytest.approx(cash, abs=0.01)
    assert result["pnl"] == pytest.approx(sum(p["pnl"] for p in result["picks"]), abs=0.01)
    assert result["trades"] == sum(p["trades"] for p in result["picks"])


def test_winning_exit_larger_than_the_stocks_capital_is_one_fill(lake):
    # A 6% swing makes a winner's exit worth more than the stock's capital.
    _seed(lake, {"AAA": 2.5})
    pick = run_day(DAY, top_k=1, capital=100_000)["picks"][0]
    assert max(f["qty"] * f["price"] for f in pick["fills"]) > 100_000
    held = 0.0
    for fill in pick["fills"]:
        before, held = held, held + (fill["qty"] if fill["side"] == "BUY" else -fill["qty"])
        if fill["reason"] in ("flip_exit", "time_exit"):
            assert before and held == 0


def test_position_left_by_a_short_day_is_marked_at_its_last_bar(lake):
    _seed(lake, last_minutes=70)
    pick = run_day(DAY, top_k=1)["picks"][0]
    last = pick["fills"][-1]
    assert last["reason"] == "open"
    assert last["time"] == datetime.combine(DAY, time(10, 24))
    assert last["fee"] > 0
    # Only a mark: the position is still held.
    held = last["qty"] if last["side"] == "SELL" else -last["qty"]
    assert pick["timeline"][-1] == {"time": last["time"], "pnl": pick["pnl"], "position": held}


@pytest.mark.parametrize(("until", "reason"), [("15:14", "open"), ("15:15", "eod_exit")])
def test_a_position_at_the_last_bar_is_open_until_the_day_is_done(lake, until, reason):
    _seed(lake, {"AAA": 1.0})
    # Prices stand still after 13:30, so nothing flips the position out.
    path = lake / f"ohlcv/symbol=AAA/year={DAY.year}/month={DAY.month:02d}/data.parquet"
    frame = pd.read_parquet(path).sort_values("timestamp")
    flat = frame.timestamp >= datetime.combine(DAY, time(13, 30))
    ohlc = ["open", "high", "low", "close"]
    frame.loc[flat, ohlc] = frame.loc[flat, "open"].iloc[0]
    frame.to_parquet(path, index=False)

    pick = run_day(DAY, top_k=1, until=until)["picks"][0]
    assert pick["fills"][-1]["reason"] == reason
    assert (pick["timeline"][-1]["position"] == 0) == (reason == "eod_exit")


def test_timeline_covers_every_minute_and_ends_on_the_result(lake):
    _seed(lake)
    # BBB has no bar in one minute: the total keeps its last value there.
    path = lake / f"ohlcv/symbol=BBB/year={DAY.year}/month={DAY.month:02d}/data.parquet"
    frame = pd.read_parquet(path)
    hole = datetime.combine(DAY, time(12, 2))
    frame[frame.timestamp != hole].to_parquet(path, index=False)

    result = run_day(DAY, top_k=2)
    minutes = [datetime.combine(DAY, time(9, 45)) + timedelta(minutes=i) for i in range(345)]
    first, second = (p["timeline"] for p in result["picks"])
    assert [r["time"] for r in result["timeline"]] == [r["time"] for r in first] == minutes
    assert [r["time"] for r in second] == [m for m in minutes if m != hole]
    for pick in result["picks"]:
        assert pick["timeline"][0] == {"time": minutes[0], "pnl": 0, "position": 0}
        assert pick["timeline"][-1]["pnl"] == pick["pnl"]
        assert pick["timeline"][-1]["position"] == 0
        # The entry minute shows the position, already charged for both sides.
        entry = pick["fills"][0]
        row = next(r for r in pick["timeline"] if r["time"] == entry["time"])
        assert abs(row["position"]) == entry["qty"]
    assert result["timeline"][-1]["pnl"] == result["pnl"]
    at = minutes.index(hole)
    assert result["timeline"][at]["pnl"] == round(first[at]["pnl"] + second[at - 1]["pnl"], 2)


@pytest.mark.parametrize("tick_exits", [False, True])
def test_stop_and_target_fills_name_their_leg(lake, tick_exits):
    _seed(lake, {"AAA": 1.0})
    options = {"top_k": 1, "stop_pct": 1.0, "target_pct": 1.5, "tick_exits": tick_exits}
    first, second = run_day(DAY, **options)["picks"][0]["fills"][:2]
    assert (first["reason"], second["reason"]) == ("entry", "target")

    # A 2% spike against the entry, two bars after it.
    path = lake / f"ohlcv/symbol=AAA/year={DAY.year}/month={DAY.month:02d}/data.parquet"
    frame = pd.read_parquet(path)
    row = frame.timestamp == first["time"] + timedelta(minutes=2)
    side, away = ("low", 0.98) if first["side"] == "BUY" else ("high", 1.02)
    frame.loc[row, side] = round(first["price"] * away, 2)
    frame.to_parquet(path, index=False)

    fills = run_day(DAY, **options)["picks"][0]["fills"]
    assert fills[0] == first
    assert fills[1]["reason"] == "stop"
    inside = fills[1]["time"] - first["time"] - timedelta(minutes=2)
    assert inside in ((timedelta(seconds=20), timedelta(seconds=40)) if tick_exits else (
        timedelta(0),
    ))


def _before(rows: list[dict], cut: datetime) -> list[dict]:
    """*rows* stamped before *cut*, less the closing fill booked at the last bar."""
    return [r for r in rows if r["time"] < cut and r["reason"] not in ("open", "eod_exit")]


@pytest.mark.parametrize("options", [
    {},
    {"stop_pct": 1.0, "target_pct": 1.5},
    {"stop_pct": 1.0, "target_pct": 1.5, "tick_exits": True},
    {"flip": True, "stop_pct": 0.3, "target_pct": 5.0, "tick_exits": True},
])
def test_a_run_cut_off_at_a_minute_is_the_full_run_up_to_it(lake, options):
    """The page replays a day from one full run; this is what makes that honest."""
    _seed(lake)
    # A 2% spike both ways in two minutes, so stops fire too, not only targets.
    for path in lake.glob(f"ohlcv/*/year={DAY.year}/month={DAY.month:02d}/data.parquet"):
        frame = pd.read_parquet(path)
        spike = frame.timestamp.isin([datetime.combine(DAY, time(h, 32)) for h in (10, 13)])
        frame.loc[spike, "low"] *= 0.98
        frame.loc[spike, "high"] *= 1.02
        frame.to_parquet(path, index=False)
    full = run_day(DAY, **options)
    reasons = {f["reason"] for p in full["picks"] for f in p["fills"]}
    assert ("stop" in reasons) == ("stop_pct" in options)
    fills = [f["time"].replace(second=0) for p in full["picks"] for f in p["fills"]]
    # Around every kind of moment: before, at and just after a fill, and mid-candle.
    cuts = {f + timedelta(minutes=m) for f in (*fills[:3], fills[-1]) for m in (0, 1)}
    cuts |= {datetime.combine(DAY, time.fromisoformat(t)) for t in (
        "09:50", "10:32", "10:33", "11:45", "13:03", "14:30", "15:14", "15:15", "15:16",
    )}
    for cut in sorted(cuts):
        part = run_day(DAY, until=f"{cut:%H:%M}", **options)
        assert [p["symbol"] for p in part["picks"]] == [p["symbol"] for p in full["picks"]]
        for mine, whole in zip(part["picks"], full["picks"], strict=True):
            for kind in ("fills", "rejected"):
                assert _before(mine[kind], cut) == _before(whole[kind], cut), cut
            upto = [m["pnl"] for m in whole["timeline"] if m["time"] < cut]
            assert [m["pnl"] for m in mine["timeline"]] == upto, cut
            assert mine["pnl"] == upto[-1], cut
        assert part["timeline"] == [m for m in full["timeline"] if m["time"] < cut]
        assert part["pnl"] == part["timeline"][-1]["pnl"]


def test_a_lone_stop_is_refused(lake):
    _seed(lake)
    with pytest.raises(ValueError, match="together"):
        run_day(DAY, stop_pct=1.0)


def test_days_and_refusals(lake):
    assert list_days() == []
    _seed(lake)
    assert list_days() == SESSIONS[9:]
    with pytest.raises(DayRunRefusedError, match="no bars"):
        run_day(date(2026, 9, 21))
    with pytest.raises(DayRunRefusedError, match="scan_time"):
        run_day(DAY, scan_time="10:30", entry_start="10:00")
    with pytest.raises(DayRunRefusedError, match="first entry at 09:50"):
        run_day(DAY, until="09:49")


def test_the_strategy_is_chosen_by_name(lake):
    _seed(lake)
    plain = run_day(DAY)
    sweep = run_day(DAY, strategy="sweep_poc", tick_exits=True)
    # The same stocks are picked; only what trades them changes.
    assert [p["symbol"] for p in sweep["picks"]] == [p["symbol"] for p in plain["picks"]]
    known = {"entry", "stop", "target", "time_exit", "level_exit", "eod_exit", "open"}
    assert {f["reason"] for p in sweep["picks"] for f in p["fills"]} <= known
    assert sweep["pnl"] == pytest.approx(sum(p["pnl"] for p in sweep["picks"]), abs=0.02)
    with pytest.raises(DayRunRefusedError, match="unknown strategy"):
        run_day(DAY, strategy="nope")


def test_a_late_scan_moves_the_first_entry(lake):
    _seed(lake)
    result = run_day(DAY, scan_time="11:00")
    assert result["entry_start"] == "11:00"
    times = [f["time"].strftime("%H:%M") for p in result["picks"] for f in p["fills"]]
    assert times and min(times) > "11:00"


def test_route(lake):
    _seed(lake)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    assert client.get("/api/ticklab/days").json()["days"][-1] == DAY.isoformat()

    answer = client.post("/api/ticklab/run", json={"day": DAY.isoformat(), "top_k": 1})
    assert answer.status_code == 200
    first = answer.json()["picks"][0]["fills"][0]
    minutes = [m["time"] for m in answer.json()["picks"][0]["timeline"]]
    assert first["time"] in minutes
    assert minutes == [m["time"] for m in answer.json()["timeline"]]
    # The chart's convention: epoch seconds of the IST wall clock.
    stamp = pd.Timestamp(first["time"], unit="s", tz="UTC").tz_convert("Asia/Kolkata")
    assert stamp.date() == DAY and stamp.strftime("%H:%M") >= "09:50"

    assert client.post("/api/ticklab/run", json={"day": "2026-09-21"}).status_code == 400
    bad = {"day": DAY.isoformat(), "stop": "tick"}
    assert client.post("/api/ticklab/run", json=bad).status_code == 422
    bad = {"day": DAY.isoformat(), "strategy": "nope"}
    assert client.post("/api/ticklab/run", json=bad).status_code == 422
    sweep = {"day": DAY.isoformat(), "strategy": "sweep_poc", "tick_exits": True}
    assert client.post("/api/ticklab/run", json=sweep).status_code == 200
    for extra in ({"stop_pct": 1}, {"target_pct": 1}, {"stop_pct": 0, "target_pct": 1}):
        bad = {"day": DAY.isoformat(), **extra}
        assert client.post("/api/ticklab/run", json=bad).status_code == 422
    good = {"day": DAY.isoformat(), "stop_pct": 1, "target_pct": 2, "tick_exits": True,
            "until": "12:00"}
    assert client.post("/api/ticklab/run", json=good).status_code == 200
    for until, status in (("09:00", 400), ("25:00", 422)):
        bad = {"day": DAY.isoformat(), "until": until}
        assert client.post("/api/ticklab/run", json=bad).status_code == status
    for scan in ("09:00", "09:34", "12:00"):  # too early for 20 bars, or past the selector
        bad = {"day": DAY.isoformat(), "scan_time": scan}
        assert client.post("/api/ticklab/run", json=bad).status_code == 422


def test_summarise_uses_precomputed_timelines(lake, monkeypatch):
    from tradex_market_data.intraday_selector import stored_trading_days
    from tradex_runtime import ticklab_day
    from tradex_runtime.ticklab_day import load_bars, select_picks, summarise, warmup_start

    _seed(lake)
    days = stored_trading_days(lake)
    by_symbol, symbols, notes = select_picks(lake, DAY, "09:45", 2, "halftrend")
    bars = load_bars(symbols, warmup_start(days, DAY), DAY, None)

    sentinel = [{"time": datetime.combine(DAY, time(9, 45)), "pnl": 42.0, "position": 0}]
    calls: list[int] = []
    real_timeline = ticklab_day._timeline

    def spy_timeline(fills, minutes, slippage):
        calls.append(len(minutes))
        return real_timeline(fills, minutes, slippage)

    monkeypatch.setattr(ticklab_day, "_timeline", spy_timeline)

    result = summarise(
        DAY,
        by_symbol,
        symbols,
        bars,
        [],
        top_k=2,
        scan_time="09:45",
        entry_start="09:50",
        capital=200_000,
        slippage_bps=5.0,
        notes=notes,
        precomputed_timelines={symbols[0]: sentinel},
    )
    assert result["picks"][0]["timeline"] == sentinel
    # Only the uncached second symbol invoked _timeline.
    assert len(calls) == 1
