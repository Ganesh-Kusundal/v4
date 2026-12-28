"""The client for NSE's MCP servers, against a fake of its one network call."""

from __future__ import annotations

import json
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import pytest
from tradex_market_data.nse_mcp import Nse, NseError, read_frame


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
