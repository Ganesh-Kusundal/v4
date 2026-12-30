"""Tick lab with the momentum strategy: its own pick rule, on a small synthetic lake."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.market_calendar import IST
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_runtime.ticklab_day import fresh_headlines, run_day, select_picks
from tradex_runtime.ticklab_paper import TickLabPaperSession
from trading.tests.interface import test_ticklab_route as lab

#: The momentum pick rule needs a 20-day average, so more history than the lab's 12 days.
SESSIONS = [d.date() for d in pd.bdate_range("2026-09-01", periods=25)]
DAY = SESSIONS[-1]


@pytest.fixture
def lake(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    monkeypatch.setattr(lab, "SESSIONS", SESSIONS)
    return tmp_path


def _seed(root, heavy: tuple[str, ...]) -> None:
    """The lab's three rising stocks; *heavy* ones trade three times their usual volume today."""
    for symbol, scale in lab.STOCKS.items():
        frame = lab._frame(symbol, scale)
        if symbol in heavy:
            frame.loc[frame.timestamp.dt.date == DAY, "volume"] *= 3
        for (year, month), part in frame.groupby(
            [frame.timestamp.dt.year, frame.timestamp.dt.month]
        ):
            out = root / "ohlcv" / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}"
            out.mkdir(parents=True)
            part.to_parquet(out / "data.parquet", index=False)


def test_momentum_picks_only_stocks_on_twice_their_usual_volume(lake):
    _seed(lake, heavy=("BBB", "CCC"))
    assert [p["symbol"] for p in run_day(DAY)["picks"]] == ["AAA", "BBB", "CCC"]
    result = run_day(DAY, strategy="momentum_flag")
    # Ranked by the morning's rise times its volume; AAA rose most, on ordinary volume.
    assert [p["symbol"] for p in result["picks"]] == ["BBB", "CCC"]
    assert result["pnl"] == pytest.approx(sum(p["pnl"] for p in result["picks"]), abs=0.02)


def test_momentum_picks_nothing_on_an_ordinary_day(lake):
    _seed(lake, heavy=())
    result = run_day(DAY, strategy="momentum_flag")
    assert result["picks"] == [] and result["trades"] == 0


def _floats(root, **shares: int) -> None:
    FundamentalsStore(root / "fundamentals").upsert([
        FundamentalsSnapshot(InstrumentId.parse(f"NSE:{s}"), DAY, "yahoo", float_shares=n)
        for s, n in shares.items()
    ])


def test_the_strongest_are_ordered_by_the_share_of_their_float_traded(lake):
    _seed(lake, heavy=("AAA", "BBB", "CCC"))
    assert [p["symbol"] for p in run_day(DAY, strategy="momentum_flag")["picks"]] == [
        "AAA", "BBB", "CCC",
    ]  # no float known: the biggest rise on the most volume first
    _floats(lake, AAA=10_000_000, CCC=1_000_000)  # the same volume is ten times CCC's share
    picks = run_day(DAY, strategy="momentum_flag")["picks"]
    assert [p["symbol"] for p in picks] == ["CCC", "AAA", "BBB"]
    assert picks[0]["float_traded_pct"] == pytest.approx(10 * picks[1]["float_traded_pct"])
    assert picks[0]["float_traded_pct"] > 0 and picks[2]["float_traded_pct"] is None
    # Fewer picks than candidates: the float decides who is left out.
    one = run_day(DAY, top_k=1, strategy="momentum_flag")["picks"]
    assert [p["symbol"] for p in one] == ["CCC"]


def test_a_stock_with_fresh_news_comes_first(lake):
    _seed(lake, heavy=("AAA", "BBB", "CCC"))
    _floats(lake, AAA=10_000_000, CCC=1_000_000)
    asked = []

    def news(symbols):
        asked.append(symbols)
        return {"BBB": "BBB wins a large order"}

    _, symbols, notes = select_picks(lake, DAY, "09:45", 2, "momentum_flag", news)
    assert asked == [("AAA", "BBB", "CCC")]
    assert symbols == ("BBB", "CCC")
    assert notes["BBB"]["news"] == "BBB wins a large order" and notes["CCC"]["news"] is None
    # The other strategies' picks do not look at news or float.
    assert select_picks(lake, DAY, "09:45", 2, "halftrend", news)[1:] == (("AAA", "BBB"), {})


def test_news_is_fresh_only_after_the_last_close():
    since = datetime(2026, 12, 29, 15, 30, tzinfo=IST)

    def item(heading, day, clock, *symbols, unit=1):
        stamp = datetime.fromisoformat(f"2026-12-{day}T{clock}:00+05:30").timestamp() * unit
        return {"heading": heading, "published_time": stamp, "instruments": list(symbols)}

    items = [
        item("Newest", 30, "08:10", "NSE:AAA", unit=1000),  # milliseconds
        item("Earlier today", 30, "07:00", "NSE:AAA", "NSE:BBB"),
        item("Yesterday noon", 29, "12:00", "NSE:CCC"),
        {"heading": "No time", "published_time": None, "instruments": ["NSE:CCC"]},
    ]
    assert fresh_headlines(items, since) == {"AAA": "Newest", "BBB": "Earlier today"}


def test_the_paper_session_ranks_without_news_when_the_news_source_fails():
    now = lambda: datetime(2026, 12, 30, 9, 46, tzinfo=IST)  # noqa: E731
    story = {
        "heading": "Order win", "published_time": now().timestamp(), "instruments": ["NSE:AAA"],
    }

    def session(news):
        return TickLabPaperSession(None, None, now=now, poll_seconds=None, news=news)

    working = session(lambda ids: {"items": [story]})
    assert working._fresh_news(("AAA", "BBB")) == {"AAA": "Order win"}

    def broken(ids):
        raise RuntimeError("news is down")

    assert session(broken)._fresh_news(("AAA",)) == {}
    assert session(None)._fresh_news(("AAA",)) == {}
