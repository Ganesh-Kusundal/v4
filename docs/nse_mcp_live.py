"""Serve docs/nse-mcp-reference.html with live data from NSE's two MCP servers.

    python3 docs/nse_mcp_live.py            then open http://127.0.0.1:8795
    python3 docs/nse_mcp_live.py --check    self-check, no network

NSE's servers send a CORS header that browsers reject, so a page cannot call them
directly; this passes the calls on. Nothing is written to disk.
"""

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8795
PAGE = Path(__file__).with_name("nse-mcp-reference.html")
URLS = {
    "live": "https://mcp.nseindia.in/cmmkt/mcp",
    "eod": "https://mcp.nseindia.in/bhavcopy/cm/mcp",
}
KEEP = {"live": 50, "eod": 3600}  # seconds an answer is reused, so extra tabs cost NSE nothing
REFUSED = {"force_gc"}  # clears NSE's own cache


class Nse:
    """One MCP session with one NSE server."""

    def __init__(self, name):
        self.url, self.keep = URLS[name], KEEP[name]
        self.session, self.last_id = None, 0
        self.greeted, self.greeting = 0, threading.Lock()
        self.answers, self.lock = {}, threading.Lock()
        self.slots = threading.Semaphore(3)

    def send(self, message):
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
            return response.read().decode()

    def rpc(self, method, params):
        with self.lock:
            self.last_id += 1
            wanted = self.last_id
        body = self.send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params})
        answer = read_frame(body, wanted)
        if "error" in answer:
            raise RuntimeError(answer["error"].get("message", "NSE returned an error"))
        return answer["result"]

    def open(self, seen):
        """Greet the server, unless another question did so since we saw `greeted`."""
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

    def call(self, tool, args):
        key = (tool, json.dumps(args, sort_keys=True))
        with self.slots:
            hit = self.answers.get(key)
            if hit and time.time() - hit["at"] < self.keep:
                return hit | {"cached": True}
            params = {"name": tool, "arguments": args}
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
            text = "\n".join(part.get("text", "") for part in result["content"])
            if result.get("isError"):
                raise RuntimeError(text[:300] or "The tool failed")
            answer = {
                "at": time.time(),
                "ms": round((time.perf_counter() - start) * 1000),
                "text": text,
            }
            now = time.time()
            self.answers = {k: v for k, v in self.answers.items() if now - v["at"] < self.keep}
            self.answers[key] = answer
            return answer


def read_frame(body, wanted):
    """The JSON-RPC answer from a plain JSON body or an event stream."""
    if body.lstrip().startswith("{"):
        return json.loads(body)
    frames = (
        json.loads(line[5:])
        for line in body.splitlines()
        if line[:5] == "data:" and line[5:].strip()
    )
    return next(frame for frame in frames if frame.get("id") == wanted)


SERVERS = {name: Nse(name) for name in URLS}


def handle(path, host, body):
    """(status, answer) for one POST."""
    if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
        return 403, {"error": "This helper only answers pages on this computer."}
    server = SERVERS.get(path.removeprefix("/mcp/"))
    try:
        ask = json.loads(body)
        tool, args = ask["tool"], ask.get("args", {})
    except (ValueError, KeyError, TypeError):
        return 400, {"error": "Send JSON with a tool and its args."}
    if not server or not isinstance(args, dict) or not re.fullmatch(r"\w{1,60}", str(tool)):
        return 400, {"error": "Unknown server or tool."}
    if tool in REFUSED:
        return 403, {"error": "This tool clears NSE's own cache, so it is switched off here."}
    try:
        return 200, server.call(tool, args)
    except urllib.error.HTTPError as error:
        return 502, {"error": f"NSE's server answered with HTTP {error.code}."}
    except (OSError, StopIteration, ValueError):
        return 502, {"error": "NSE's server did not answer."}
    except RuntimeError as error:
        return 502, {"error": str(error)}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, kind, data):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.reply(200, "text/html; charset=utf-8", PAGE.read_bytes())
        else:
            self.reply(404, "text/plain", b"Not found")

    def do_POST(self):
        # Only JSON: a browser will not let another site send that here.
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, "text/plain", b"Send JSON")
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20_000))
        status, answer = handle(self.path, self.headers.get("Host", ""), body)
        self.reply(status, "application/json", json.dumps(answer).encode())

    def log_message(self, *args):
        pass


def check():
    ask = lambda tool, path="/mcp/live", host="127.0.0.1:8795": handle(  # noqa: E731
        path, host, json.dumps({"tool": tool, "args": {}}).encode()
    )
    assert (
        read_frame('event: message\ndata: {"id": 1}\n\ndata: {"id": 2, "result": 5}\n', 2)["result"]
        == 5
    )
    assert ask("force_gc", "/mcp/eod")[0] == 403
    assert ask("cm_get_closing_bell", host="evil.example")[0] == 403
    assert ask("x", "/mcp/other")[0] == 400 and ask("../x")[0] == 400
    assert handle("/mcp/live", "localhost", b"[]")[0] == 400

    server, calls = SERVERS["live"], []

    def fake(message):
        calls.append(message["method"])
        if calls.count("tools/call") == 1 and message["method"] == "tools/call":
            raise urllib.error.HTTPError(server.url, 404, "session expired", {}, None)
        server.session = "s"
        return json.dumps({"id": message.get("id"), "result": {"content": [{"text": "{}"}]}})

    server.send = fake
    assert ask("a")[1]["text"] == "{}" and calls.count("initialize") == 2, (
        "a lost session is reopened"
    )
    before = len(calls)
    assert ask("a")[1]["cached"] and len(calls) == before, "a repeat is served from memory"
    server.session = None  # NSE's live server never sends a session id
    assert ask("b")[0] == ask("c")[0] == 200 and calls.count("initialize") == 2, (
        "one greeting is enough for many questions"
    )
    print("ok")


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
        print(f"Open http://127.0.0.1:{PORT}  (Ctrl+C stops it)", flush=True)
        # The default queue of 5 resets connections when the page asks many questions at once.
        ThreadingHTTPServer.request_queue_size = 128
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
