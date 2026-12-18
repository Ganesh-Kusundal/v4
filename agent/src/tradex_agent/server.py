"""Dependency-free MCP (JSON-RPC 2.0) stdio server exposing the research tools.

MCP is JSON-RPC over stdio: ``initialize``, ``tools/list``, ``tools/call``. This
implements just enough of the protocol to be a real MCP server without pulling in
the SDK; a client (Claude Desktop, an IDE, or the agent loop) launches it and
calls the tools. All tools are the deterministic core — no LLM, no broker.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any, TextIO

from tradex_agent import brain_tools
from tradex_agent.schemas import (
    ALLOWED_TOOL_NAMES,
    CHAT_TOOL_SPECS,
    MCP_ONLY_TOOL_NAMES,
    TOOL_ARG_MODELS,
    is_order_capable_name,
    parse_tool_args,
    tool_specs,
    validate_backtest_args,
    validate_data_coverage_args,
    validate_market_history_args,
)
from tradex_agent.tools import (
    backtest,
    backtest_intraday_screener,
    compute_indicator,
    data_coverage,
    get_broker_status,
    get_correlation,
    get_fundamentals,
    get_futures_contracts,
    get_market_breadth,
    get_market_depth,
    get_market_news,
    get_options_chain,
    get_portfolio,
    get_seasonality,
    get_system_health,
    get_top_movers,
    get_trading_state,
    instrument_quote,
    instrument_search,
    list_indicators,
    list_scanners,
    list_strategies,
    market_history,
    market_overview_tiles,
    propose_order,
    query_datalake_sql,
    run_intraday_screener,
    run_scanner,
    screen_universe_momentum,
)

_PROTOCOL_VERSION = "2024-11-05"
_SERVER_INFO = {"name": "tradex-agent", "version": "0.1.0"}


def _call_backtest(arguments: dict[str, Any]) -> Any:
    return backtest(**validate_backtest_args(parse_tool_args("backtest", arguments)))


def _call_list_strategies(arguments: dict[str, Any]) -> Any:
    parse_tool_args("list_strategies", arguments)  # takes no arguments
    return list_strategies()


def _call_market_history(arguments: dict[str, Any]) -> Any:
    return market_history(
        **validate_market_history_args(parse_tool_args("market_history", arguments))
    )


def _call_data_coverage(arguments: dict[str, Any]) -> Any:
    return data_coverage(**validate_data_coverage_args(parse_tool_args("data_coverage", arguments)))


# -- the ported Node tools (W4D T2) ------------------------------------------


def _call_search_instruments(arguments: dict[str, Any]) -> Any:
    return instrument_search(**parse_tool_args("search_instruments", arguments))


def _call_get_quote(arguments: dict[str, Any]) -> Any:
    return instrument_quote(**parse_tool_args("get_quote", arguments))


def _call_get_fundamentals(arguments: dict[str, Any]) -> Any:
    return get_fundamentals(**parse_tool_args("get_fundamentals", arguments))


def _call_get_options_chain(arguments: dict[str, Any]) -> Any:
    return get_options_chain(**parse_tool_args("get_options_chain", arguments))


def _call_get_futures_contracts(arguments: dict[str, Any]) -> Any:
    return get_futures_contracts(**parse_tool_args("get_futures_contracts", arguments))


def _call_get_market_overview(arguments: dict[str, Any]) -> Any:
    # ``range`` is the tool's own keyword, so it is renamed on the way in rather
    # than shadowed: the argument model already refused any other key.
    args = parse_tool_args("get_market_overview", arguments)
    return market_overview_tiles(
        range_input=str(args.get("range", "3M")), market=str(args.get("market", "IN"))
    )


def _call_get_market_news(arguments: dict[str, Any]) -> Any:
    return get_market_news(**parse_tool_args("get_market_news", arguments))


def _call_get_portfolio(arguments: dict[str, Any]) -> Any:
    return get_portfolio(**parse_tool_args("get_portfolio", arguments))


def _call_get_system_health(arguments: dict[str, Any]) -> Any:
    parse_tool_args("get_system_health", arguments)  # takes no arguments
    return get_system_health()


def _call_screen_universe_momentum(arguments: dict[str, Any]) -> Any:
    return screen_universe_momentum(**parse_tool_args("screen_universe_momentum", arguments))


def _call_get_market_breadth(arguments: dict[str, Any]) -> Any:
    return get_market_breadth(**parse_tool_args("get_market_breadth", arguments))


def _call_get_top_movers(arguments: dict[str, Any]) -> Any:
    return get_top_movers(**parse_tool_args("get_top_movers", arguments))


def _call_tool(tool: str, fn: Any) -> Any:
    """The plain shape: validate against the tool's model, call it with the result."""
    return lambda arguments: fn(**parse_tool_args(tool, arguments))


def _call_query_datalake_sql(arguments: dict[str, Any]) -> Any:
    return query_datalake_sql(**parse_tool_args("query_datalake_sql", arguments))


def _screener_args(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Shape the screener arguments exactly as the REST body is shaped.

    The route validates its request model and passes ``model_dump(exclude_none)
    `` on, defaults included. Doing the same here is what keeps the tool and the
    route from running with different filter defaults.
    """
    model = TOOL_ARG_MODELS[tool].model_validate(arguments)
    return model.model_dump(exclude_none=True)


def _call_run_intraday_screener(arguments: dict[str, Any]) -> Any:
    return run_intraday_screener(**_screener_args("run_intraday_screener", arguments))


def _call_backtest_intraday_screener(arguments: dict[str, Any]) -> Any:
    return backtest_intraday_screener(**_screener_args("backtest_intraday_screener", arguments))


def _call_propose_order(arguments: dict[str, Any]) -> Any:
    return propose_order(**parse_tool_args("propose_order", arguments))


def _call_brain(fn: Any) -> Any:
    return lambda arguments: fn(**parse_tool_args(fn.__name__, arguments))


# Explicit allowlist map: dispatch is only possible for these read-only tools.
TOOL_DISPATCH: dict[str, Callable[[dict[str, Any]], Any]] = {
    "backtest": _call_backtest,
    "backtest_intraday_screener": _call_backtest_intraday_screener,
    "brain_get_run": _call_brain(brain_tools.brain_get_run),
    "brain_list_runs": _call_brain(brain_tools.brain_list_runs),
    "rule_set_get": _call_brain(brain_tools.rule_set_get),
    "rule_set_list": _call_brain(brain_tools.rule_set_list),
    "rule_set_save": _call_brain(brain_tools.rule_set_save),
    "rule_set_validate": _call_brain(brain_tools.rule_set_validate),
    "data_coverage": _call_data_coverage,
    "get_broker_status": _call_tool("get_broker_status", get_broker_status),
    "get_fundamentals": _call_get_fundamentals,
    "get_futures_contracts": _call_get_futures_contracts,
    "get_market_breadth": _call_get_market_breadth,
    "get_market_depth": _call_tool("get_market_depth", get_market_depth),
    "get_market_news": _call_get_market_news,
    "get_market_overview": _call_get_market_overview,
    "get_options_chain": _call_get_options_chain,
    "get_portfolio": _call_get_portfolio,
    "get_quote": _call_get_quote,
    "get_system_health": _call_get_system_health,
    "list_strategies": _call_list_strategies,
    "market_history": _call_market_history,
    "propose_order": _call_propose_order,
    "get_top_movers": _call_get_top_movers,
    "compute_indicator": _call_tool("compute_indicator", compute_indicator),
    "get_correlation": _call_tool("get_correlation", get_correlation),
    "get_seasonality": _call_tool("get_seasonality", get_seasonality),
    "get_trading_state": _call_tool("get_trading_state", get_trading_state),
    "list_indicators": _call_tool("list_indicators", list_indicators),
    "list_scanners": _call_tool("list_scanners", list_scanners),
    "run_scanner": _call_tool("run_scanner", run_scanner),
    "query_datalake_sql": _call_query_datalake_sql,
    "run_intraday_screener": _call_run_intraday_screener,
    "screen_universe_momentum": _call_screen_universe_momentum,
    "search_instruments": _call_search_instruments,
}


def _enforce_read_only_registry() -> None:
    """Fail closed if the registry and the allowlist drift.

    This used to be a pair of module-level ``assert`` statements, which
    ``python -O`` strips — leaving an order-capable name dispatchable in
    exactly the deployment that was supposed to be safest.
    """
    missing = sorted(set(ALLOWED_TOOL_NAMES) - set(TOOL_DISPATCH))
    extra = sorted(set(TOOL_DISPATCH) - set(ALLOWED_TOOL_NAMES))
    if missing or extra:
        raise RuntimeError(
            f"agent tool registry disagrees with the allowlist: missing={missing} extra={extra}"
        )
    forbidden = sorted(name for name in TOOL_DISPATCH if is_order_capable_name(name))
    if forbidden:
        raise RuntimeError(f"order-capable tool in the read-only registry: {forbidden}")


_enforce_read_only_registry()


def _dispatch(name: str, arguments: dict[str, Any], *, allow_mcp_only: bool = False) -> Any:
    """Run one allowlisted tool. The write tools need ``allow_mcp_only``: only the
    local stdio MCP server passes it, so HTTP and the chat loop are refused."""
    tool_name = str(name or "").strip()
    if is_order_capable_name(tool_name) or (
        tool_name in MCP_ONLY_TOOL_NAMES and not allow_mcp_only
    ):
        raise PermissionError(f"tool not allowed: {tool_name!r}")
    handler = TOOL_DISPATCH.get(tool_name)
    if handler is None:
        raise KeyError(tool_name)
    return handler(arguments)


def handle_request(request: dict[str, Any], *, allow_mcp_only: bool = False) -> dict[str, Any]:
    """Handle one JSON-RPC request object; return the response *body*.

    ``allow_mcp_only`` lists and dispatches ``MCP_ONLY_TOOL_NAMES``; only the
    stdio entry points pass it (``POST /api/mcp`` does not).

    The caller stamps ``jsonrpc``/``id`` and decides whether to write it (only
    for requests, not notifications).
    """
    method = request.get("method")
    if method == "initialize":
        return {
            "result": {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": _SERVER_INFO,
            }
        }
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        specs = tool_specs() if allow_mcp_only else [dict(t) for t in CHAT_TOOL_SPECS]
        return {"result": {"tools": specs}}
    if method == "tools/call":
        # A client that sends a non-object `params` is making a bad request,
        # not killing the server. Both shapes become a tool error below.
        params = request.get("params")
        if not isinstance(params, dict):
            return {
                "result": {
                    "content": [{"type": "text", "text": "error: params must be an object"}],
                    "isError": True,
                }
            }
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            result = _dispatch(str(name), dict(arguments), allow_mcp_only=allow_mcp_only)
        except Exception as exc:  # tool errors are reported, not raised to the client
            return {
                "result": {
                    "content": [{"type": "text", "text": f"error: {exc}"}],
                    "isError": True,
                }
            }
        return {"result": {"content": [{"type": "text", "text": json.dumps(result)}]}}
    return {"error": {"code": -32601, "message": f"unknown method: {method!r}"}}


def serve(stdin: TextIO, stdout: TextIO) -> None:
    """Run the stdio loop: read one JSON-RPC message per line, write responses.

    Every line is forgiven. A line that is not JSON is skipped; a line that is
    JSON but not an object gets ``-32600`` and the loop continues. The previous
    loop indexed the parsed value, so ``null`` (or ``[]``, or ``"hi"``) ended
    the session with an ``AttributeError`` — one malformed line from any client
    and the conversation was over.
    """
    for line in stdin:
        line = line.strip()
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
        is_request = request.get("id") is not None
        if not is_request:
            continue  # notification: no response
        # Local stdio: the write tools' only door.
        body = handle_request(request, allow_mcp_only=True)
        response = {"jsonrpc": "2.0", "id": request.get("id"), **body}
        stdout.write(json.dumps(response) + "\n")
        stdout.flush()


def main() -> None:
    serve(sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
