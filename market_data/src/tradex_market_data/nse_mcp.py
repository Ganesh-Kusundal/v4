"""NSE's two public MCP servers: the live market and the end-of-day reports.

NSE's terms allow information and learning only, and rule out storing the data and
collecting it automatically. So ask only when a person wants the answer, never from a
timer, and never write an answer to disk: it stays in memory for a short time.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from datetime import time as clock
from typing import Any, Literal

from tradex_domain.market_calendar import IST, is_trading_day

from tradex_market_data.cache import SingleFlight, TTLCache, cached_call

URLS = {
    "live": "https://mcp.nseindia.in/cmmkt/mcp",
    "eod": "https://mcp.nseindia.in/bhavcopy/cm/mcp",
}
KEEP_S = {"live": 50.0, "eod": 3600.0}


class NseError(RuntimeError):
    """NSE did not give a usable answer; the text says why and can be shown."""


class Nse:
    """One MCP session with one NSE server."""

    def __init__(self, name: str) -> None:
        self.url, self.keep = URLS[name], KEEP_S[name]
        self.session: str | None = None
        self.last_id, self.lock = 0, threading.Lock()
        # The live server never sends a session id, so greetings are counted instead.
        self.greeted, self.greeting = 0, threading.Lock()
        self.slots = threading.Semaphore(3)
        self.answers, self.flights = TTLCache(), SingleFlight()

    def send(self, message: dict[str, Any]) -> str:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "mcp-client/1.0",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(self.url, json.dumps(message).encode(), headers)
        with urllib.request.urlopen(request, timeout=25) as response:
            self.session = response.headers.get("Mcp-Session-Id") or self.session
            return str(response.read().decode())

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.last_id += 1
            wanted = self.last_id
        body = self.send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params})
        answer = read_frame(body, wanted)
        if "error" in answer:
            raise NseError(answer["error"].get("message", "NSE returned an error"))
        result: dict[str, Any] = answer["result"]
        return result

    def open(self, seen: int) -> None:
        """Greet the server, unless another question did so since we saw ``greeted``."""
        with self.greeting:
            if self.greeted != seen:
                return
            self.session = None
            self.rpc(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-client", "version": "1.0"},
                },
            )
            self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.greeted += 1

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """``{at, ms, text}``: when NSE answered, how long it took, and its answer."""
        answer: dict[str, Any] = cached_call(
            self.answers,
            self.flights,
            (tool, json.dumps(args, sort_keys=True)),
            lambda: self._ask(tool, args),
            self.keep,
        )
        return answer

    def _ask(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        params = {"name": tool, "arguments": args}
        try:
            with self.slots:
                if not self.greeted:
                    self.open(0)
                seen, start = self.greeted, time.perf_counter()
                try:
                    result = self.rpc("tools/call", params)
                except urllib.error.HTTPError as error:
                    if error.code not in (400, 404):  # both mean the session expired
                        raise
                    self.open(seen)
                    start = time.perf_counter()
                    result = self.rpc("tools/call", params)
                took = round((time.perf_counter() - start) * 1000)
            text = "\n".join(part.get("text", "") for part in result["content"])
        except urllib.error.HTTPError as error:
            raise NseError(f"NSE's server answered with HTTP {error.code}.") from error
        except (OSError, http.client.HTTPException) as error:
            raise NseError("NSE's server did not answer.") from error
        except (StopIteration, ValueError, KeyError) as error:
            raise NseError("NSE's server sent an answer that could not be read.") from error
        if result.get("isError"):
            raise NseError(text[:300] or "The tool failed")
        return {"at": time.time(), "ms": took, "text": text}


def read_frame(body: str, wanted: int) -> dict[str, Any]:
    """The JSON-RPC answer from a plain JSON body or an event stream."""
    if body.lstrip().startswith("{"):
        plain: dict[str, Any] = json.loads(body)
        return plain
    frames = (
        json.loads(line[5:])
        for line in body.splitlines()
        if line[:5] == "data:" and line[5:].strip()
    )
    return next(frame for frame in frames if frame.get("id") == wanted)


def opening_gap(quote: dict[str, Any]) -> tuple[Literal["pre-open", "open", "none"], float | None]:
    """Whether one ``cm_get_stock_quote`` answer shows today's open yet, and its gap in percent.

    Worked out from the open and the last close, because NSE's own ``change`` fields are
    still the day before's until trading starts. Until the pre-open result (09:08) the
    whole quote is the day before's, so it gets no gap.
    """
    try:
        stock = quote["stock"]
        asked = datetime.fromisoformat(quote["updatedAt"]).astimezone(IST)
        opened, last_close = float(stock["openPrice"]), float(stock["preClosePrice"])
    except (KeyError, TypeError, ValueError):
        return "none", None
    if opened <= 0 or last_close <= 0:
        return "none", None
    traded_today = str(stock.get("latestTimestamp"))[:10] == asked.date().isoformat()
    # The pre-open auction fills at one price, so the day's range is that price alone.
    pre_open = (
        is_trading_day(asked.date())
        and clock(9, 8) <= asked.time() < clock(9, 15)
        and opened == stock.get("highPrice") == stock.get("lowPrice")
    )
    if not (traded_today or pre_open):
        return "none", None
    return ("open" if traded_today else "pre-open"), round(
        (opened - last_close) / last_close * 100, 2
    )


SERVERS = {name: Nse(name) for name in URLS}
