"""Bind the interface-layer code the agent tools call, and run the hybrid MCP server.

``tradex_agent`` may not import this layer, so the edge points the other way:
importing this module registers the lake query functions, the overview route's
datalake loader and the readiness helper with ``tradex_agent.services``. The
package ``__init__`` imports it, and ``tradex-agent`` (the stdio server) starts
here, running DuckDB/datalake tools locally while proxying live broker and app
tools to the FastAPI ``POST /api/mcp`` endpoint.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any, TextIO

import httpx
from tradex_agent import services
from tradex_agent.schemas import ALLOWED_TOOL_NAMES
from tradex_agent.server import handle_request


def _lake() -> Any:
    from tradex_interfaces.routes import lake_query

    return lake_query


def _overview_loader() -> Any:
    from tradex_interfaces.routes.market_overview import datalake_loader

    return datalake_loader


def _readiness() -> Any:
    from tradex_interfaces._helpers import readiness

    return readiness


services.bind(lake=_lake, overview_loader=_overview_loader, readiness=_readiness)

DEFAULT_API_URL: str = "http://127.0.0.1:8000"

LOCAL_TOOLS: frozenset[str] = frozenset(
    {
        "backtest",
        "backtest_intraday_screener",
        "data_coverage",
        "get_market_breadth",
        "get_market_overview",
        "get_top_movers",
        "list_strategies",
        "market_history",
        "query_datalake_sql",
        "run_intraday_screener",
        "screen_universe_momentum",
    }
)

BACKEND_TOOLS: frozenset[str] = frozenset(ALLOWED_TOOL_NAMES) - LOCAL_TOOLS


def resolve_api_url(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the live backend URL from CLI flags, ``TRADEX_API_URL``, or default."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--api-url", default=None)
    args = list(sys.argv[1:] if argv is None else argv)
    ns, _ = parser.parse_known_args(args)
    if ns.offline:
        return None
    if ns.api_url is not None:
        return str(ns.api_url).strip() or None
    environ = os.environ if env is None else env
    if "TRADEX_API_URL" in environ:
        return str(environ["TRADEX_API_URL"]).strip() or None
    return DEFAULT_API_URL


def _extract_rpc_body(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    body: dict[str, Any] = {}
    if "result" in payload:
        body["result"] = payload["result"]
    if "error" in payload:
        body["error"] = payload["error"]
    return body or None


def _tool_error(message: str) -> dict[str, Any]:
    return {
        "result": {
            "content": [{"type": "text", "text": message}],
            "isError": True,
        }
    }


def _proxy_backend_request(
    request: dict[str, Any],
    *,
    api_url: str,
    client: httpx.Client | None,
) -> dict[str, Any]:
    target = f"{api_url.rstrip('/')}/api/mcp"
    try:
        if client is not None:
            response = client.post(target, json=request)
        else:
            with httpx.Client(timeout=30.0) as own_client:
                response = own_client.post(target, json=request)
        response.raise_for_status()
        body = _extract_rpc_body(response.json())
    except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPError, ValueError) as exc:
        return _tool_error(
            f"error: live trading backend not reachable at {api_url} "
            "(start with `./scripts/dev_stack.sh start`); "
            f"DuckDB/datalake tools still work offline ({exc})"
        )
    if body is None:
        return _tool_error(
            f"error: invalid MCP response from live trading backend at {api_url}"
        )
    return body


def dispatch_bridged_request(
    request: dict[str, Any],
    *,
    api_url: str | None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Dispatch one JSON-RPC request: proxy backend tools to FastAPI or run locally."""
    if request.get("method") == "tools/call":
        params = request.get("params")
        if isinstance(params, dict):
            tool_name = str(params.get("name") or "").strip()
            if tool_name in BACKEND_TOOLS and api_url is not None:
                return _proxy_backend_request(request, api_url=api_url, client=client)
    return handle_request(request)


def serve_bridged(
    stdin: TextIO,
    stdout: TextIO,
    *,
    api_url: str | None = None,
    client: httpx.Client | None = None,
) -> None:
    """Run the hybrid MCP stdio loop, proxying backend tools when ``api_url`` is set."""
    client_ctx: AbstractContextManager[httpx.Client | None] = (
        nullcontext(client)
        if client is not None or api_url is None
        else httpx.Client(timeout=30.0)
    )
    with client_ctx as active_client:
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(request, dict):
                invalid = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "invalid request"},
                }
                stdout.write(json.dumps(invalid) + "\n")
                stdout.flush()
                continue
            if request.get("id") is None:
                continue
            body = dispatch_bridged_request(request, api_url=api_url, client=active_client)
            response = {"jsonrpc": "2.0", "id": request.get("id"), **body}
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> None:
    """Start the hybrid MCP stdio server."""
    api_url = resolve_api_url(argv)
    serve_bridged(sys.stdin, sys.stdout, api_url=api_url)


if __name__ == "__main__":
    main()
