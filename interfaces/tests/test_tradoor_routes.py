"""The three read-only routes Tradoor Terminal's charts read."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tradex_domain.universe import load_universe  # noqa: E402
from tradex_interfaces.routes import tradoor  # noqa: E402
from tradex_interfaces.routes.deps import get_session  # noqa: E402
from tradex_market_data.errors import (  # noqa: E402
    BrokerUnavailable,
    GatewayError,
    InstrumentNotFound,
)

IST = timezone(timedelta(hours=5, minutes=30))
#: Monday; the Friday before it, 25 December, was an exchange holiday.
NOW = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
ODD = ["ARE&M", "BAJAJ-AUTO", "GVT&D", "J&KBANK", "M&M", "M&MFIN", "NAM-INDIA"]


def ist(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=IST).timestamp() * 1000)


def utc(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=UTC).timestamp() * 1000)


def bar(t: int, close: float = 10.0) -> dict:
    return {"t": t, "o": 9.0, "h": 11.0, "l": 8.0, "c": close, "v": 5.0}


def minutes(first: date, last: datetime) -> list[dict]:
    """Every 1m bar of the sessions from ``first`` until ``last``."""
    out, day = [], first
    while day <= last.date():
        if day.weekday() < 5 and day != date(2026, 12, 25):
            opened = datetime.combine(day, time(9, 15), IST)
            stamps = (opened + timedelta(minutes=i) for i in range(375))
            out += [bar(int(s.timestamp() * 1000)) for s in stamps if s <= last]
        day += timedelta(days=1)
    return out


class History:
    def __init__(self) -> None:
        self.bars: dict[tuple[str, str], list[dict]] = {}
        self.calls: list[dict] = []
        self.error: Exception | None = None

    def history_wire(self, instrument, timeframe, start, end, **kw):
        self.calls.append({"instrument": instrument, "start": start, "end": end, **kw})
        if self.error:
            raise self.error
        if (instrument, timeframe) not in self.bars:
            raise InstrumentNotFound(f"unknown instrument: {instrument}")
        low, high = start.timestamp() * 1000, end.timestamp() * 1000
        rows = [b for b in self.bars[instrument, timeframe] if low <= b["t"] <= high]
        return {"bars": rows[-5000:]}


class Quotes:
    def __init__(self) -> None:
        self.known: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.error: Exception | None = None

    def quotes(self, ids, broker=None, **kw):
        self.calls.append(list(ids))
        if self.error:
            raise self.error
        return {"quotes": {i: self.known[i] for i in ids if i in self.known}, "errors": {}}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(tradoor, "_now", lambda: NOW)
    app = fastapi.FastAPI()
    app.include_router(tradoor.router)
    app.dependency_overrides[get_session] = lambda: None
    app.state.history = History()
    app.state.quotes = Quotes()

    @app.exception_handler(GatewayError)
    async def envelope(_request, exc):
        return JSONResponse({"error": {"message": exc.message}}, status_code=exc.status)

    return app


@pytest.fixture
def client(app):
    return TestClient(app)


def candles(client, **params):
    answer = client.get("/api/nse/candles", params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_minute_bar_keeps_its_true_time(app, client):
    app.state.history.bars["NSE:RELIANCE", "1m"] = minutes(date(2026, 12, 28), NOW)
    rows = candles(client, symbol="RELIANCE", interval="1m")
    assert rows[0] == [utc(2026, 12, 28, 3, 45), 9.0, 11.0, 8.0, 10.0, 5.0]
    assert rows[-1][0] == ist(2026, 12, 28, 10, 0)


def test_a_day_is_midnight_utc_of_its_ist_date_and_a_week_its_monday(app, client):
    app.state.history.bars["NSE:TCS", "1d"] = [bar(ist(2026, 12, 24)), bar(ist(2026, 12, 28))]
    app.state.history.bars["NSE:TCS", "1w"] = [bar(ist(2026, 12, 21)), bar(ist(2026, 12, 29))]
    assert [r[0] for r in candles(client, symbol="TCS", interval="1d")] == [
        utc(2026, 12, 24),
        utc(2026, 12, 28),
    ]
    assert [r[0] for r in candles(client, symbol="TCS", interval="1w")] == [utc(2026, 12, 21)]


def test_a_page_is_full_across_a_weekend_and_a_holiday(app, client):
    app.state.history.bars["NSE:RELIANCE", "1m"] = minutes(date(2026, 11, 2), NOW)
    rows = candles(client, symbol="RELIANCE", interval="1m", limit=500)
    assert len(rows) == 500
    # A suspension longer than the first window must not read as the start of history.
    gap = minutes(date(2026, 8, 3), datetime(2026, 9, 30, 16, tzinfo=IST))
    app.state.history.bars["NSE:HALTED", "1m"] = gap + minutes(date(2026, 12, 28), NOW)
    assert len(candles(client, symbol="HALTED", interval="1m", limit=500)) == 500


def test_a_young_listing_gives_what_it_has(app, client):
    app.state.history.bars["NSE:NEWCO", "1m"] = minutes(date(2026, 12, 28), NOW)[-30:]
    assert len(candles(client, symbol="NEWCO", interval="1m", limit=500)) == 30


def test_start_and_end_are_inclusive_and_nothing_is_outside_them(app, client):
    app.state.history.bars["NSE:RELIANCE", "1m"] = minutes(date(2026, 12, 21), NOW)
    end, start = ist(2026, 12, 24, 12, 0), ist(2026, 12, 24, 11, 0)
    rows = candles(client, symbol="RELIANCE", interval="1m", start=start, end=end)
    assert (rows[0][0], rows[-1][0], len(rows)) == (start, end, 61)
    rows = candles(client, symbol="RELIANCE", interval="1m", end=end, limit=10)
    assert (rows[-1][0], len(rows)) == (end, 10)


def test_a_daily_end_names_the_last_day_served(app, client):
    app.state.history.bars["NSE:TCS", "1d"] = [
        bar(ist(2026, 12, d)) for d in (21, 22, 23, 24, 28)
    ]
    rows = candles(client, symbol="TCS", interval="1d", end=utc(2026, 12, 23))
    assert [r[0] for r in rows] == [utc(2026, 12, 21), utc(2026, 12, 22), utc(2026, 12, 23)]


def test_only_a_page_that_reaches_now_asks_the_broker(app, client):
    app.state.history.bars["NSE:RELIANCE", "1m"] = minutes(date(2026, 12, 14), NOW)
    candles(client, symbol="RELIANCE", interval="1m", limit=10)
    candles(client, symbol="RELIANCE", interval="1m", limit=10, end=ist(2026, 12, 23, 12, 0))
    now, old = app.state.history.calls
    assert (now["source"], now["fill_gaps"], now["end"]) == ("auto", True, NOW)
    assert (old["source"], old["fill_gaps"]) == ("datalake", False)


@pytest.mark.parametrize("symbol", ODD)
def test_an_odd_symbol_is_listed_and_charted_under_a_plain_name(app, client, symbol):
    plain = symbol.replace("&", "_").replace("-", "_")
    app.state.history.bars[f"NSE:{symbol}", "1m"] = minutes(date(2026, 12, 28), NOW)
    assert candles(client, symbol=plain, interval="1m")
    wire = client.get("/api/catalog").json()
    row = next(
        r for r in (dict(zip(wire["columns"], m)) for m in wire["markets"]["nse"])
        if r["symbol"] == plain
    )
    assert (row["native"], row["base"]) == (symbol, symbol)
    assert (row["quote"], row["class"]) == ("INR", "stock")


def test_the_catalogue_lists_the_universe_with_names_and_prices(app, client):
    app.state.quotes.known["NSE:RELIANCE"] = {"ltp": 1500.0, "volume": 10.0, "change_pct": -1.5}
    wire = client.get("/api/catalog").json()
    rows = {r["symbol"]: r for r in (dict(zip(wire["columns"], m)) for m in wire["markets"]["nse"])}
    assert len(rows) == len(load_universe("nifty500"))
    assert wire["venues"] == [{"id": "nse", "label": "NSE", "count": len(rows), "error": None}]
    reliance = rows["RELIANCE"]
    assert (reliance["name"], reliance["native"]) == ("Reliance Industries Ltd.", None)
    assert (reliance["lastPrice"], reliance["quoteVolume24h"], reliance["changePct"]) == (
        1500.0,
        15000.0,
        -1.5,
    )
    assert rows["TCS"]["lastPrice"] is None


def test_the_catalogue_stands_without_quotes(app, client):
    app.state.quotes.error = BrokerUnavailable("down")
    assert client.get("/api/catalog").json()["markets"]["nse"]


@pytest.mark.parametrize(
    "params",
    [
        {"symbol": "NOSUCH", "interval": "1m"},
        {"symbol": "TCS", "interval": "2h"},
        {"symbol": "TCS", "interval": "1m", "limit": 0},
        {"symbol": "TCS", "interval": "1m", "limit": 2001},
        {"symbol": "TCS", "interval": "1m", "start": 2_000_000_000_000, "end": 1_000_000_000_000},
        {"symbol": "TCS", "interval": "1m", "end": 10**18},
        {"symbol": "../x", "interval": "1m"},
    ],
)
def test_a_bad_question_is_refused(client, params):
    answer = client.get("/api/nse/candles", params=params)
    assert 400 <= answer.status_code < 500
    assert answer.json()


def test_a_failure_is_never_an_empty_page(app, client):
    app.state.history.error = BrokerUnavailable("down")
    answer = client.get("/api/nse/candles", params={"symbol": "TCS", "interval": "1m"})
    assert answer.status_code >= 500
    answer = client.get("/api/nse/latest", params={"interval": "1m", "symbols": "TCS"})
    assert answer.status_code >= 500


def test_latest_gives_the_last_two_bars_and_leaves_out_a_bad_symbol(app, client):
    app.state.history.bars["NSE:M&M", "1m"] = minutes(date(2026, 12, 28), NOW)
    got = client.get("/api/nse/latest", params={"interval": "1m", "symbols": "M_M,NOSUCH"}).json()
    assert list(got) == ["M_M"]
    assert [r[0] for r in got["M_M"]] == [ist(2026, 12, 28, 9, 59), ist(2026, 12, 28, 10, 0)]
    assert all(c["fill_gaps"] for c in app.state.history.calls)


def test_latest_days_are_one_quote_call_with_the_previous_close(app, client):
    app.state.quotes.known = {
        "NSE:M&M": {
            "ltp": 105.0,
            "prev_close": 100.0,
            "volume": 7.0,
            "ohlc": {"open": 101.0, "high": 104.0, "low": 99.0, "close": 100.0},
        },
        "NSE:TCS": {"ltp": 50.0, "prev_close": None, "volume": None, "ohlc": None},
        "NSE:INFY": {"ltp": None},
    }
    got = client.get("/api/nse/latest", params={"interval": "1d", "symbols": "M_M,TCS,INFY,NO"})
    today = utc(2026, 12, 28)
    assert got.json() == {
        "M_M": [[today, 101.0, 105.0, 99.0, 105.0, 7.0, 100.0]],
        "TCS": [[today, 50.0, 50.0, 50.0, 50.0, 0.0, None]],
    }
    assert app.state.quotes.calls == [["NSE:M&M", "NSE:TCS", "NSE:INFY", "NSE:NO"]]


@pytest.mark.parametrize(
    ("now", "day"),
    [
        (datetime(2026, 12, 27, 12, 0, tzinfo=IST), utc(2026, 12, 24)),  # Sunday after a holiday
        (datetime(2026, 12, 28, 8, 0, tzinfo=IST), utc(2026, 12, 24)),  # before the open
        (datetime(2026, 12, 28, 20, 0, tzinfo=IST), utc(2026, 12, 28)),  # after the close
    ],
)
def test_a_quote_belongs_to_the_last_session_that_opened(app, client, monkeypatch, now, day):
    monkeypatch.setattr(tradoor, "_now", lambda: now)
    app.state.quotes.known["NSE:TCS"] = {"ltp": 50.0}
    got = client.get("/api/nse/latest", params={"interval": "1d", "symbols": "TCS"}).json()
    assert got["TCS"][0][0] == day


def test_latest_refuses_too_many_symbols(client):
    many = ",".join(f"S{i}" for i in range(501))
    answer = client.get("/api/nse/latest", params={"interval": "1d", "symbols": many})
    assert answer.status_code == 400


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 28, 20, 0, tzinfo=IST),  # after the close
        datetime(2026, 12, 28, 8, 0, tzinfo=IST),  # before the open
        datetime(2026, 12, 27, 12, 0, tzinfo=IST),  # Sunday
        datetime(2026, 12, 25, 12, 0, tzinfo=IST),  # holiday
    ],
)
def test_a_poll_outside_a_session_never_asks_the_broker(app, client, monkeypatch, now):
    monkeypatch.setattr(tradoor, "_now", lambda: now)
    app.state.history.bars["NSE:TCS", "1m"] = minutes(date(2026, 12, 23), NOW)
    client.get("/api/nse/latest", params={"interval": "1m", "symbols": "TCS"})
    calls = app.state.history.calls
    assert calls
    assert {(c["source"], c["fill_gaps"]) for c in calls} == {("datalake", False)}


def test_polls_moments_apart_ask_for_the_same_window(app, client, monkeypatch):
    app.state.history.bars["NSE:TCS", "1m"] = minutes(date(2026, 12, 28), NOW)
    for second in (3, 11):
        monkeypatch.setattr(tradoor, "_now", lambda s=second: NOW.replace(second=s, microsecond=7))
        client.get("/api/nse/latest", params={"interval": "1m", "symbols": "TCS"})
    assert [c["end"] for c in app.state.history.calls] == [NOW, NOW]
