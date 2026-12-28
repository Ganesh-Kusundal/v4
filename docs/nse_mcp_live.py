"""Serve docs/nse-mcp-reference.html with live data from NSE's two MCP servers.

    .venv/bin/python docs/nse_mcp_live.py            then open http://127.0.0.1:8795
    .venv/bin/python docs/nse_mcp_live.py --check    self-check, no network

NSE's servers send a CORS header that browsers reject, so a page cannot call them
directly; this passes the calls on, through the client the app itself uses.
Nothing is written to disk.
"""

import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tradex_market_data.nse_mcp import SERVERS, NseError

PORT = 8795
PAGE = Path(__file__).with_name("nse-mcp-reference.html")
REFUSED = {"force_gc"}  # clears NSE's own cache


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
    asked = time.time()
    try:
        answer = server.call(tool, args)
    except NseError as error:
        return 502, {"error": str(error)}
    return 200, answer | {"cached": answer["at"] < asked}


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
    assert ask("force_gc", "/mcp/eod")[0] == 403
    assert ask("cm_get_closing_bell", host="evil.example")[0] == 403
    assert ask("x", "/mcp/other")[0] == 400 and ask("../x")[0] == 400
    assert handle("/mcp/live", "localhost", b"[]")[0] == 400

    SERVERS["live"].send = lambda message: json.dumps(
        {"id": message.get("id"), "result": {"content": [{"text": "{}"}]}}
    )
    assert ask("a")[1]["cached"] is False and ask("a")[1]["cached"] is True
    print("ok")


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
        print(f"Open http://127.0.0.1:{PORT}  (Ctrl+C stops it)", flush=True)
        # The default queue of 5 resets connections when the page asks many questions at once.
        ThreadingHTTPServer.request_queue_size = 128
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
