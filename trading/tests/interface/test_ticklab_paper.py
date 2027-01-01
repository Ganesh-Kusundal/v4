"""Tick lab's live paper session: a stored day replayed as live quotes, on an injected clock."""

from __future__ import annotations

import shutil
import threading
from dataclasses import replace
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_brokers import PaperBroker
from tradex_domain import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import IST
from tradex_interfaces.fastapi_app import _lifespan
from tradex_interfaces.routes.ticklab import router
from tradex_market_data.feed.service import FeedRegistry, MarketFeed
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus
from tradex_replay.synthetic_ticks import SyntheticTickGenerator
from tradex_runtime.ticklab_day import run_day
from tradex_runtime.ticklab_paper import PaperRefusedError, TickLabPaperSession
from trading.tests.interface.test_ticklab_route import DAY, STOCKS, _seed

PROTECTED = {"stop_pct": 1.0, "target_pct": 1.5, "tick_exits": True}
MINUTE = timedelta(minutes=1)


def at(text: str) -> datetime:
    return datetime.combine(DAY, time.fromisoformat(text))


class Broker:
    """The feed's broker. Only its quote stream works; anything else fails the test."""

    def __init__(self) -> None:
        self.callback = None
        self.wire: set[str] = set()
        self.refused: list[str] = []

    def subscribe_quotes(self, instruments, callback):
        self.callback = callback
        self.wire |= {i.symbol for i in instruments}
        return self

    def unsubscribe_instruments(self, instruments) -> None:
        self.wire -= {i.symbol for i in instruments}

    def set_reconnect_hook(self, hook) -> None:
        pass

    def unsubscribe(self, subscription=None) -> None:
        pass

    dispose = close = unsubscribe

    def __getattr__(self, name):
        if name.startswith("_") or name in ("capabilities", "broker_id", "name"):
            raise AttributeError(name)
        self.refused.append(name)
        raise AssertionError(f"the paper session touched broker.{name}")


class Market:
    """A stored day played out: the lake fills and quotes arrive as the clock moves."""

    def __init__(self, tmp_path: Path, monkeypatch, stocks: dict[str, float] = STOCKS) -> None:
        self.full, self.live = tmp_path / "full", tmp_path / "live"
        self._env = monkeypatch
        self.now = at("09:00")
        _seed(self.full, stocks)
        self.use(self.full)
        loader = MarketWindowLoader()
        self.bars = {
            s: loader.load(Equity.of("NSE", s), Timeframe.M1, at("09:15"), at("15:30")).candles
            for s in stocks
        }
        self.store(None)
        self.bus = ThreadSafeReactiveBus()
        self.broker = Broker()
        self.registry = FeedRegistry(MarketFeed(self.broker, self.bus))
        self.session = self.new_session()

    def new_session(self) -> TickLabPaperSession:
        return TickLabPaperSession(
            self.bus, self.registry, now=lambda: self.now.replace(tzinfo=IST), poll_seconds=None
        )

    def use(self, root: Path) -> None:
        self._env.setenv("TRADEX_DATALAKE_ROOT", str(root))

    def store(self, last: str | None) -> None:
        """Write the lake as it stands once today's *last* bar is stored."""
        end = at(last) if last else datetime.combine(DAY, time.min)
        shutil.rmtree(self.live, ignore_errors=True)
        for path in self.full.rglob("*.parquet"):
            frame = pd.read_parquet(path)
            frame = frame[frame.timestamp <= end]
            if len(frame):
                out = self.live / path.relative_to(self.full)
                out.parent.mkdir(parents=True)
                frame.to_parquet(out, index=False)
        self.use(self.live)

    def poll(self, now: str) -> dict:
        self.now = at(now)
        self.session.poll()
        return self.session.state()

    def play(self, first: str, last: str) -> None:
        """Send the quotes of the minutes *first* to *last*, four a bar, second by second."""
        generator = SyntheticTickGenerator(None, method="ohlc")
        minute = at(first)
        while minute <= at(last):
            bars = [b[int((minute - at("09:15")) / MINUTE)] for b in self.bars.values()]
            for quotes in zip(*(generator.iter_ticks(b) for b in bars), strict=True):
                for quote in quotes:
                    self.now = quote.timestamp
                    if quote.instrument.symbol in self.broker.wire:
                        self.broker.callback(
                            replace(quote, timestamp=quote.timestamp.replace(tzinfo=IST))
                        )
            self.session.poll()
            minute += MINUTE

    def go_live(self, minute: str, **params) -> dict:
        """Start during *minute*, let its bar be stored, and warm up."""
        self.now = at(minute) + timedelta(seconds=20)
        self.store(minute)
        self.session.start(**params)
        self.session.poll()
        return self.poll((at(minute) + timedelta(seconds=65)).time().isoformat())

    def offline(self, **params) -> dict:
        self.use(self.full)
        return run_day(DAY, **params)


@pytest.fixture
def market(tmp_path, monkeypatch) -> Market:
    return Market(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    "params", [{}, {"tick_exits": True}, PROTECTED, PROTECTED | {"flip": True}]
)
def test_a_day_on_live_quotes_equals_the_offline_run(market, params):
    params = {"top_k": 2, "capital": 200_000} | params
    assert market.go_live("09:45", **params)["status"] == "running"
    market.play("09:46", "15:29")
    state = market.poll("15:31")

    assert state["status"] == "finished"
    offline = market.offline(**params)
    assert offline["trades"] > 2
    assert state["run"] == offline
    assert state["message"].endswith("a server restart loses it.")
    health = state["health"]
    assert (health["missed_minutes"], health["stale"], health["dropped_quotes"]) == (0, False, 0)
    assert market.broker.wire == set()
    assert market.broker.refused == []


def test_a_late_start_begins_flat_from_the_next_whole_minute(market):
    state = market.go_live("11:00", top_k=1)
    assert state["status"] == "running" and "11:01" in state["message"]
    assert state["run"]["picks"][0]["fills"] == []
    market.play("11:01", "15:29")
    run = market.poll("15:31")["run"]
    fills = run["picks"][0]["fills"]
    assert fills and min(f["time"] for f in fills) >= at("11:01")
    assert fills[0]["reason"] == "entry"
    # Every minute once: stored through 11:00, live from 11:01.
    minutes = [r["time"] for r in run["picks"][0]["timeline"]]
    assert minutes == [at("09:45") + i * MINUTE for i in range(345)]


def test_a_feed_gap_is_reported_after_the_quotes_come_back(market):
    market.go_live("09:45", top_k=2)
    market.play("09:46", "11:00")
    assert market.session.state()["health"]["missed_minutes"] == 0
    market.play("12:31", "15:29")
    state = market.poll("15:31")
    assert state["status"] == "finished"
    health = state["health"]
    assert health["missed_minutes"] == 180
    assert set(health["missed_by_symbol"].values()) == {90}
    assert len(health["missed_by_symbol"]) == 2
    assert health["stale"] is False and health["last_quote_age_s"] < 60
    assert state["message"].endswith(
        "Minutes of bars missed: 180 (minutes without a trade count too), "
        "so results may differ from a backtest."
    )


def test_a_feed_dead_to_the_close_is_reported_while_running_and_after(market):
    market.go_live("09:45", top_k=1)
    market.play("09:46", "11:00")
    assert market.poll("11:02")["health"]["stale"] is False
    state = market.poll("11:05")
    assert state["status"] == "running"
    assert state["health"]["stale"] is True
    assert state["health"]["missed_by_symbol"] == {"AAA": 4}
    assert 240 < state["health"]["last_quote_age_s"] < 310
    assert "No quotes for AAA in the last 4 min." in state["message"]
    assert "valued at its last price" in state["message"]

    state = market.poll("15:31")
    assert state["status"] == "finished"
    assert state["health"]["stale"] is True
    assert state["health"]["missed_minutes"] == 269  # 11:01 to 15:29
    assert "No quotes for AAA in the last 269 min." in state["message"]
    market.now = at("18:00")
    assert market.session.state() == state


def test_a_feed_that_never_sends_a_quote_is_stale(market):
    assert market.go_live("11:00", top_k=1)["health"] == {
        "missed_minutes": 0,
        "missed_by_symbol": {"AAA": 0},
        "last_quote_age_s": None,
        "stale": False,
        "dropped_quotes": 0,
    }
    health = market.poll("11:04")["health"]
    assert health["stale"] and health["last_quote_age_s"] is None
    assert health["missed_minutes"] == 3


def test_quotes_past_the_queue_limit_are_dropped_and_counted(market, monkeypatch):
    monkeypatch.setattr("tradex_runtime.ticklab_paper._QUEUE_SIZE", 3)
    market.go_live("11:00", top_k=1)
    market.play("11:01", "11:01")  # four quotes before the next poll
    state = market.session.state()
    assert state["health"]["dropped_quotes"] == 1
    assert "Quotes dropped because trading fell behind: 1." in state["message"]


def test_an_open_position_is_marked_open_while_the_day_runs(market):
    market.go_live("09:45", top_k=1)
    for minute in pd.date_range(at("09:46"), at("12:00"), freq="min"):
        market.play(f"{minute:%H:%M}", f"{minute:%H:%M}")
        fills = market.session.state()["run"]["picks"][0]["fills"]
        if fills:
            break
    assert [f["reason"] for f in fills] == ["entry", "open"]


def test_quotes_of_the_minutes_already_warmed_up_are_dropped(market):
    market.now = at("11:00:20")
    market.store("11:00")
    market.session.start(top_k=1)
    market.session.poll()
    market.play("11:00", "11:01")  # the partial minute, and one while the bars are awaited
    market.play("11:02", "11:03")
    minutes = [r["time"] for r in market.session.state()["run"]["picks"][0]["timeline"]]
    assert minutes[-3:] == [at("11:00"), at("11:01"), at("11:02")]
    assert len(minutes) == len(set(minutes))


def test_it_waits_for_the_scan_then_for_the_bars_then_gives_up(market):
    market.session.start(top_k=1)
    assert market.poll("09:44:59")["status"] == "waiting_for_scan"
    state = market.poll("09:45")
    assert state["status"] == "waiting_for_bars" and "0 of 3" in state["message"]
    market.store("09:44")
    assert "0 of 3" in market.poll("09:45:20")["message"]  # not yet time to look again
    assert "Picked AAA" in market.poll("09:45:30")["message"]
    market.store("09:45")
    assert market.poll("09:46:05")["status"] == "running"

    market.session = market.new_session()
    market.store(None)
    market.now = at("09:30")
    market.session.start(top_k=1)
    assert market.poll("10:14:59")["status"] == "waiting_for_bars"
    state = market.poll("10:16")
    assert state["status"] == "error" and "0 of 3" in state["message"]


def test_a_failed_lake_read_is_tried_again_a_few_times(market, monkeypatch):
    # The live sync replaces lake files while the session reads them.
    monkeypatch.setattr("tradex_runtime.ticklab_paper.select_picks", _torn_read)
    market.now = at("11:00")
    market.store("11:00")
    market.session.start(top_k=1)
    for second in range(0, 25, 5):
        assert market.poll(f"11:00:{second:02d}")["status"] == "waiting_for_bars"
    monkeypatch.undo()
    market.use(market.live)
    assert "Picked AAA" in market.poll("11:00:25")["message"]

    market.session.stop()
    monkeypatch.setattr("tradex_runtime.ticklab_paper.select_picks", _torn_read)
    market.session.start(top_k=1)
    states = [market.poll(f"11:01:{second:02d}") for second in range(0, 30, 5)]
    assert [s["status"] for s in states[-2:]] == ["waiting_for_bars", "error"]
    assert states[-1]["message"] == "OSError: torn file"


def test_failed_reads_count_again_from_zero_after_a_good_one(market, monkeypatch):
    reads = []

    def every_other_read_fails(*_args):
        reads.append(1)
        return _torn_read() if len(reads) % 2 else (0, 3)

    monkeypatch.setattr("tradex_runtime.ticklab_paper.scan_coverage", every_other_read_fails)
    market.now = at("09:45")
    market.session.start(top_k=1)
    for minute in range(46, 60):
        assert market.poll(f"09:{minute}")["status"] == "waiting_for_bars"
    assert len(reads) == 14  # seven failures, none of them in a row


def _torn_read(*_args):
    raise OSError("torn file")


def test_a_pick_whose_hand_over_bar_never_comes_is_named(market):
    market.now = at("11:00:20")
    market.store("10:59")
    market.session.start(top_k=1)
    market.session.poll()
    assert market.poll("11:03:59")["status"] == "waiting_for_bars"
    state = market.poll("11:04:05")
    assert state["status"] == "running" and "No stored 11:00 bar for AAA" in state["message"]


def test_stop_detaches_everything_and_can_be_repeated(market):
    market.go_live("09:45", top_k=1)
    market.play("09:46", "11:00")
    callback = market.broker.callback
    market.session.stop()
    before = market.session.state()
    assert before["status"] == "stopped" and before["run"] is not None
    assert market.broker.wire == set()

    market.broker.wire = {"AAA"}  # a UI chart still streams the stock
    market.broker.callback = callback
    market.play("11:01", "11:30")
    market.session.stop()
    assert market.session.state() == before
    assert market.session._quotes.empty()


def test_a_failure_ends_the_session_and_leaves_the_feed(market):
    market.go_live("09:45", top_k=1)

    def boom(bar):
        raise RuntimeError("bad bar")

    market.session._batches[0].pipeline.push_candle = boom
    market.play("09:46", "09:47")
    state = market.session.state()
    assert (state["status"], state["message"]) == ("error", "RuntimeError: bad bar")
    assert market.broker.wire == set()


def test_start_is_refused_when_it_cannot_trade(market):
    market.session.start(top_k=1)
    with pytest.raises(PaperRefusedError, match="already running"):
        market.session.start(top_k=1)
    market.session.stop()
    market.now = at("15:15")
    with pytest.raises(PaperRefusedError, match="too late"):
        market.session.start()
    market.now = at("10:00") + timedelta(days=(5 - DAY.weekday()))
    with pytest.raises(PaperRefusedError, match="not a trading day"):
        market.session.start()
    market.now = at("09:00")
    market.session.start()  # a stopped session can start again
    assert market.session.state()["status"] == "waiting_for_scan"


def test_its_own_thread_runs_it_and_stop_ends_the_thread(market):
    session = TickLabPaperSession(
        market.bus, market.registry, now=lambda: market.now, poll_seconds=0.001
    )
    session.start()
    thread = session._thread
    session.stop()
    assert not thread.is_alive()
    assert session.state()["status"] == "stopped"


def test_a_start_during_a_stop_keeps_its_own_subscription(market):
    market.now = at("09:00")
    session = market.session
    session.start(top_k=1)
    detach, starts = session._detach, []

    def detach_with_a_start_waiting():
        starts.append(threading.Thread(target=session.start, daemon=True))
        starts[0].start()
        starts[0].join(0.2)
        assert starts[0].is_alive()  # held back until this stop() is done
        detach()

    session._detach = detach_with_a_start_waiting
    session.stop()
    starts[0].join(5)
    assert session.state()["status"] == "waiting_for_scan"


@pytest.fixture
def client(market, monkeypatch):
    """The routes over *market*'s feed, on its clock, inside the served app's lifespan."""
    monkeypatch.setattr(
        "tradex_runtime.ticklab_paper.TickLabPaperSession",
        partial(TickLabPaperSession, now=lambda: market.now, poll_seconds=None),
    )
    app = FastAPI(lifespan=_lifespan)
    app.include_router(router)
    app.state.session = SimpleNamespace(bus=market.bus, broker=market.broker)
    app.state.feed_registry = market.registry
    with TestClient(app) as client:
        yield client


def test_routes_start_report_and_stop(client, market):
    paper = "/api/ticklab/paper"
    assert client.get(paper).json()["status"] == "idle"
    assert client.post(f"{paper}/stop").json()["status"] == "idle"

    market.now = at("11:00:20")
    market.store("11:00")
    body = {"top_k": 1, "capital": 200_000, "tick_exits": True}
    answer = client.post(f"{paper}/start", json=body)
    assert answer.status_code == 200
    assert answer.json()["params"].items() >= body.items()
    assert answer.json()["run"] is None and answer.json()["health"] is None
    assert client.post(f"{paper}/start", json=body).status_code == 409

    market.session = client.app.state.ticklab_paper
    market.session.poll()
    market.poll("11:01:05")
    market.play("11:01", "15:29")
    market.poll("15:31")
    state = client.get(paper).json()
    assert state["status"] == "finished"
    assert state["health"]["missed_by_symbol"] == {"AAA": 0}
    pick = state["run"]["picks"][0]
    # The chart's convention: epoch seconds of the IST wall clock.
    assert pick["timeline"][-1]["time"] == int(at("15:29").replace(tzinfo=IST).timestamp())
    assert state["started_at"] == int(at("11:00:20").replace(tzinfo=IST).timestamp())
    assert pick["fills"]
    assert client.post(f"{paper}/stop").json() == state


@pytest.mark.parametrize(
    ("now", "detail"),
    [("2026-10-10T10:00", "not a trading day"), (f"{DAY}T15:15", "too late")],
)
def test_route_refuses_a_day_or_time_that_cannot_trade(client, market, now, detail):
    market.now = datetime.fromisoformat(now)
    answer = client.post("/api/ticklab/paper/start", json={})
    assert answer.status_code == 409 and detail in answer.json()["detail"]


def test_route_refuses_without_a_live_feed_and_bad_settings(client):
    start = "/api/ticklab/paper/start"
    assert client.post(start, json={"entry_start": "09:30"}).status_code == 400
    for bad in ({"stop_pct": 1}, {"scan_time": "10:00"}, {"day": DAY.isoformat()}):
        assert client.post(start, json=bad).status_code == 422
    client.app.state.session.broker = PaperBroker()
    without_data = client.post(start, json={})
    client.app.state.feed_registry = None
    for answer in (without_data, client.post(start, json={})):
        assert answer.status_code == 409 and "no live market feed" in answer.json()["detail"]


def test_server_shutdown_stops_the_live_session_first(client, market):
    client.post("/api/ticklab/paper/start", json={})
    session = client.app.state.ticklab_paper
    seen = []
    client.app.state.session.stop = lambda: seen.append(session.state()["status"])
    client.__exit__(None, None, None)
    assert seen == ["waiting_for_scan"]
    assert session.state()["status"] == "stopped"
    client.__enter__()


def test_stop_accepts_timeout_s(market):
    from unittest.mock import MagicMock

    fake_thread = MagicMock()
    session = market.session
    session._thread = fake_thread
    session.stop(timeout_s=0.1)
    fake_thread.join.assert_called_once_with(timeout=0.1)


def _fresh_summarise_for_session(session: TickLabPaperSession) -> dict:
    from tradex_runtime.ticklab_day import first_entry_time, summarise
    from tradex_runtime.ticklab_paper import SCAN_TIME

    p = session._params
    return summarise(
        session._day,
        session._candidates,
        session._symbols,
        session._bars,
        [r for batch in session._batches for r in batch.pipeline.recorded_fills],
        top_k=p["top_k"],
        scan_time=session._first_scan,
        entry_start=(
            session._first_scan
            if session._rolling
            else first_entry_time(p["entry_start"], SCAN_TIME)
        ),
        capital=p["capital"],
        slippage_bps=p["slippage_bps"],
        day_over=session._status == "finished",
        notes=session._notes,
    )


def test_paper_warmup_caches_history_bars_across_late_minute_retries(market, monkeypatch):
    from tradex_runtime import ticklab_paper

    day_calls: list[tuple] = []
    load_calls: list[tuple] = []
    real_days = ticklab_paper.stored_trading_days
    real_load = ticklab_paper.load_bars

    def spy_days(*args, **kwargs):
        day_calls.append(args)
        return real_days(*args, **kwargs)

    def spy_load(*args, **kwargs):
        load_calls.append(args)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(ticklab_paper, "stored_trading_days", spy_days)
    monkeypatch.setattr(ticklab_paper, "load_bars", spy_load)

    market.now = at("11:00:20")
    market.store("11:00")
    # Drop BBB's 11:00 bar so only BBB is late on the first warmup attempt.
    bbb_path = market.live / f"ohlcv/symbol=BBB/year={DAY.year}/month={DAY.month:02d}/data.parquet"
    frame = pd.read_parquet(bbb_path)
    frame[frame.timestamp < at("11:00")].to_parquet(bbb_path, index=False)

    market.session.start(top_k=2)
    market.session.poll()  # picks AAA, BBB; sets through=11:00

    first_state = market.poll("11:01:05")
    assert first_state["status"] == "waiting_for_bars"
    assert len(day_calls) == 1
    assert len(load_calls) == 1
    assert load_calls[0][0] == ("AAA", "BBB")
    assert load_calls[0][1] < DAY
    assert load_calls[0][2:] == (DAY, None)
    assert market.session._pending.cached_warmup is not None

    # Now BBB's 11:00 bar arrives on disk.
    market.store("11:00")
    second_state = market.poll("11:01:15")
    assert second_state["status"] == "running"
    assert len(day_calls) == 1
    assert len(load_calls) == 2
    assert load_calls[1] == (("BBB",), DAY, DAY, None)

    for sym in ("AAA", "BBB"):
        stamps = [b.timestamp for b in market.session._bars[sym]]
        assert stamps[-1] == at("11:00")
        assert stamps == sorted(set(stamps))


def test_paper_state_reuses_incremental_timeline_without_recomputing(market, monkeypatch):
    from tradex_runtime import ticklab_day

    timeline_calls: list[int] = []
    real_timeline = ticklab_day._timeline

    def spy_timeline(fills, minutes, slippage):
        timeline_calls.append(len(minutes))
        return real_timeline(fills, minutes, slippage)

    monkeypatch.setattr(ticklab_day, "_timeline", spy_timeline)

    market.go_live("09:45", top_k=1, entry_start="11:00")
    s1 = market.session.state()
    calls_after_first = len(timeline_calls)
    assert calls_after_first == 1

    # Second state() with no new bar or fill must not recompute _timeline.
    s2 = market.session.state()
    assert len(timeline_calls) == calls_after_first
    assert s2["run"] == s1["run"]

    # Playing 09:46..09:47 closes bar 09:46 with no fill -> only appended.
    market.play("09:46", "09:47")
    s3 = market.session.state()
    assert len(timeline_calls) == calls_after_first
    tl1 = s1["run"]["picks"][0]["timeline"]
    tl3 = s3["run"]["picks"][0]["timeline"]
    assert len(tl3) == len(tl1) + 1
    assert tl3[-1]["time"] == at("09:46")
    assert tl3[:-1] == tl1

    # Must match summarise() called without precomputed_timelines.
    expected = _fresh_summarise_for_session(market.session)
    assert s3["run"] == expected


def test_paper_incremental_timeline_matches_summarise_with_fills(market, monkeypatch):
    from tradex_runtime import ticklab_day

    timeline_calls: list[int] = []
    real_timeline = ticklab_day._timeline

    def spy_timeline(fills, minutes, slippage):
        timeline_calls.append(len(minutes))
        return real_timeline(fills, minutes, slippage)

    monkeypatch.setattr(ticklab_day, "_timeline", spy_timeline)

    market.go_live("09:45", top_k=1, **PROTECTED)
    saw_fill = False
    for minute in pd.date_range(at("09:46"), at("12:30"), freq="min"):
        market.play(f"{minute:%H:%M}", f"{minute:%H:%M}")
        state = market.session.state()
        if state["run"]["picks"][0]["fills"]:
            saw_fill = True
        monkeypatch.setattr(ticklab_day, "_timeline", real_timeline)
        expected = _fresh_summarise_for_session(market.session)
        monkeypatch.setattr(ticklab_day, "_timeline", spy_timeline)
        assert state["run"] == expected, minute

    assert saw_fill
    # Repeated state() after fills with no new bar must reuse the cache.
    calls_before = len(timeline_calls)
    s_again = market.session.state()
    assert len(timeline_calls) == calls_before
    assert s_again["run"] == state["run"]

    # Finishing flips day_over=True; must equal offline run and cache thereafter.
    market.play("12:31", "15:29")
    done = market.poll("15:31")
    assert done["status"] == "finished"
    assert done["run"] == market.offline(top_k=1, **PROTECTED)
    calls_after_finish = len(timeline_calls)
    assert market.session.state()["run"] == done["run"]
    assert len(timeline_calls) == calls_after_finish

    # Resetting for a new session clears the timeline cache cleanly.
    market.session._reset({}, None)
    assert market.session._timeline_cache == {}
    assert market.session._timeline_fill_counts == {}
