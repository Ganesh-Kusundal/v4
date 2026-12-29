"""The client for NSE's MCP servers, against a fake of its one network call."""

from __future__ import annotations

import json
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import pytest
from tradex_market_data.nse_mcp import Nse, NseError, opening_gap, read_frame


class FakeNse(Nse):
    """Answers every tool with ``{}`` and records what was sent."""

    def __init__(self, *failures: Exception | dict) -> None:
        super().__init__("live")
        self.sent: list[str] = []
        self.failures = list(failures)  # what the first tool calls get instead

    def send(self, message: dict) -> str:
        self.sent.append(message["method"])
        result: dict = {"content": [{"type": "text", "text": "{}"}]}
        if message["method"] == "tools/call" and self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            result = failure
        return json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result})


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://nse.example", code, "no", None, None)  # type: ignore[arg-type]


def test_an_event_stream_gives_the_frame_that_was_asked_for() -> None:
    body = 'event: message\ndata: {"id": 1}\n\ndata: {"id": 2, "result": 5}\n'
    assert read_frame(body, 2)["result"] == 5


def test_a_repeat_is_served_from_memory() -> None:
    nse = FakeNse()
    first = nse.call("a", {})
    assert nse.call("a", {}) == first
    assert nse.sent.count("tools/call") == 1


def test_two_people_asking_at_once_cost_nse_one_call() -> None:
    nse, start = FakeNse(), threading.Barrier(2)

    def ask(_: int) -> dict:
        start.wait(timeout=5)
        return nse.call("a", {})

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(ask, range(2)))
    assert nse.sent.count("tools/call") == 1


def test_one_greeting_is_enough_for_many_questions() -> None:
    """The live server never sends a session id, so its absence is not a lost session."""
    nse = FakeNse()
    for tool in "abc":
        nse.call(tool, {})
    assert nse.session is None
    assert nse.sent.count("initialize") == 1


def test_a_lost_session_is_reopened_once() -> None:
    nse = FakeNse(http_error(404))
    assert nse.call("a", {})["text"] == "{}"
    assert nse.sent.count("initialize") == 2


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (http_error(503), "HTTP 503"),
        (TimeoutError("timed out"), "did not answer"),
        ({"isError": True, "content": [{"type": "text", "text": "market is shut"}]}, "market is"),
    ],
)
def test_a_failure_is_one_readable_error_and_is_not_remembered(failure, message) -> None:
    nse = FakeNse(failure)
    with pytest.raises(NseError, match=message):
        nse.call("a", {})
    assert nse.call("a", {})["text"] == "{}"


def _quote(asked_utc: str, last_trade: str, **stock) -> dict:
    """RELIANCE as NSE answered at 09:12 on 29 Dec 2026, before the bell."""
    return {
        "updatedAt": asked_utc,
        "stock": {
            "symbol": "RELIANCE",
            "openPrice": 1231.0,
            "highPrice": 1231.0,
            "lowPrice": 1231.0,
            "preClosePrice": 1230.4,
            "lastTradedPrice": 1231.0,
            "change": 2.2,  # still the day before's: never the gap
            "perChange": 0.18,
            "volume": 16548,
            "latestTimestamp": last_trade,
            **stock,
        },
    }


_PRE_OPEN = "2026-12-29T03:42:32.698690835Z"  # 09:12 IST, NSE's own nine-digit stamp


@pytest.mark.parametrize(
    ("quote", "reading"),
    [
        (_quote(_PRE_OPEN, "2026-12-28 16:00:27"), ("pre-open", 0.05)),
        # 09:20: trading has started, so the open is the day's own.
        (
            _quote("2026-12-29T03:50:32.045654666Z", "2026-12-29 09:20:27", lowPrice=1225.1),
            ("open", 0.05),
        ),
        # 08:50: the quote still holds the day before, whatever it looks like.
        (_quote("2026-12-29T03:20:00Z", "2026-12-28 16:00:27"), ("none", None)),
        # 09:12 with the day before's range still in it: no pre-open result for this stock.
        (_quote(_PRE_OPEN, "2026-12-28 16:00:27", lowPrice=1225.1), ("none", None)),
        # 09:12 on a Sunday: a stock that sat at one price on Friday is not a pre-open result.
        (_quote("2026-12-27T03:42:32Z", "2026-12-24 16:00:27"), ("none", None)),
        (_quote(_PRE_OPEN, "2026-12-28 16:00:27", preClosePrice=0.0), ("none", None)),
        ({"error": "Symbol 'NOPE123' not found"}, ("none", None)),
    ],
)
def test_the_opening_gap_is_read_only_from_a_quote_that_shows_today(quote, reading) -> None:
    assert opening_gap(quote) == reading
