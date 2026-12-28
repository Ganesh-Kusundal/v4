"""W4D T2: the tool registry equals the ported inventory, and stays read-only.

The inventory is the Node tool list (`BE/services/toolRegistry.ts`, 19 rows): two
already existed in Python, one is dropped (`read_uploaded_file`), one is dropped
by decision (`sync_datalake_gaps`), and the other fifteen are ported here.
"""

from __future__ import annotations

import pytest
from tradex_agent import server, services
from tradex_agent.schemas import (
    ALLOWED_TOOL_NAMES,
    TOOL_ARG_MODELS,
    TOOL_SPECS,
    is_order_capable_name,
)

#: The fifteen rows this task ports, by Node tool name.
PORTED = (
    "backtest_intraday_screener",
    "get_fundamentals",
    "get_futures_contracts",
    "get_market_breadth",
    "get_market_news",
    "get_market_overview",
    "get_options_chain",
    "get_portfolio",
    "get_quote",
    "get_system_health",
    "propose_order",
    "query_datalake_sql",
    "run_intraday_screener",
    "screen_universe_momentum",
    "search_instruments",
)

def test_the_registry_is_the_inventory() -> None:
    assert set(PORTED) <= set(ALLOWED_TOOL_NAMES)
    assert set(ALLOWED_TOOL_NAMES) == set(TOOL_ARG_MODELS) == set(server.TOOL_DISPATCH)
    assert {spec["name"] for spec in TOOL_SPECS} == set(ALLOWED_TOOL_NAMES)


def test_no_ported_tool_can_confirm_or_arm_a_trade() -> None:
    assert [name for name in ALLOWED_TOOL_NAMES if is_order_capable_name(name)] == []
    assert not [name for name in ALLOWED_TOOL_NAMES if "confirm" in name or "arm" in name]


def test_a_service_tool_refuses_outside_the_app() -> None:
    """No app, no service graph: the tool says so instead of building a second app."""
    services.install(None)
    body = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_portfolio", "arguments": {}},
        }
    )
    result = body["result"]
    assert result["isError"] is True
    assert "portfolio" in result["content"][0]["text"]


def test_a_service_tool_calls_the_bound_service() -> None:
    class _Quotes:
        def quote(self, instrument_id: str, broker: str | None = None) -> dict:
            return {"instrument_id": instrument_id, "broker": broker or "dhan", "ltp": 101.5}

    services.install(services.AgentServices(quotes=_Quotes()))
    try:
        body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_quote", "arguments": {"symbol": "reliance"}},
            }
        )
    finally:
        services.install(None)
    assert body["result"].get("isError") is None
    assert "NSE:RELIANCE" in body["result"]["content"][0]["text"]


def test_an_index_underlying_falls_back_to_the_index_exchange() -> None:
    """`NIFTY` is `IDX:NIFTY` in the master: `NSE:NIFTY` must not end the call."""
    from tradex_market_data.errors import InstrumentNotFound

    class _Chains:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def option_chain(self, underlying: str, *, expiry=None, live=False) -> dict:
            self.seen.append(underlying)
            if underlying == "NSE:NIFTY":
                raise InstrumentNotFound("unknown instrument")
            return {"underlying": underlying, "strikes": []}

    chains = _Chains()
    services.install(services.AgentServices(chains=chains))
    try:
        body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_options_chain", "arguments": {"underlying": "NIFTY"}},
            }
        )
    finally:
        services.install(None)
    assert chains.seen == ["NSE:NIFTY", "IDX:NIFTY"]
    assert body["result"].get("isError") is None


@pytest.mark.parametrize("tool", PORTED)
def test_every_ported_tool_rejects_an_unknown_key(tool: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        TOOL_ARG_MODELS[tool].model_validate({"bogus": 1})


def test_top_movers_compares_against_the_previous_session_only(tmp_path, monkeypatch) -> None:
    """``get_top_movers`` on a real (tiny) lake: the SQL runs, the guards hold."""
    import pandas as pd
    from tradex_agent import tools

    def write(symbol: str, month: int, bars: list[tuple[str, float]]) -> None:
        part = tmp_path / f"symbol={symbol}" / "year=2026" / f"month={month}"
        part.mkdir(parents=True)
        frame = pd.DataFrame(
            {"timestamp": pd.to_datetime([t for t, _ in bars]), "close": [c for _, c in bars]}
        )
        frame.to_parquet(part / "data.parquet")

    # The previous session sits in the month before: both partitions must be read.
    write("CUB", 11, [("2026-11-30 15:14", 225.4)])
    # A post-market bar is not the close.
    day = [("2026-12-01 09:15", 220.0), ("2026-12-01 15:14", 212.45), ("2026-12-01 18:00", 999.0)]
    write("CUB", 12, day)
    write("UP", 11, [("2026-11-30 15:14", 100.0)])
    write("UP", 12, [("2026-12-01 15:14", 110.0)])
    write("NEW", 12, [("2026-12-01 15:14", 50.0)])  # no previous session: not compared
    # The real lake routes over a tiny lake: the scoped views and the SQL both run.
    from tradex_interfaces.routes import lake_query

    monkeypatch.setattr(lake_query, "_ohlcv_base_path", lambda: tmp_path)
    lake_query._invalidate_lake_cache()

    out = tools.get_top_movers(date="2026-12-01'; DROP TABLE x", direction="losers", limit=999)
    assert out["day"] == "2026-12-01" and out["direction"] == "losers"
    assert out["lake_latest_day"] == "2026-12-01" and out["prev_day"] == "2026-11-30"
    assert out["symbols_compared"] == 2 and out["day_last_bar"] == "2026-12-01T15:14:00"
    assert out["rows"] == [
        {"symbol": "CUB", "prev_close": 225.4, "close": 212.45, "pct_change": -5.75},
        {"symbol": "UP", "prev_close": 100.0, "close": 110.0, "pct_change": 10.0},
    ]
    assert [r["symbol"] for r in tools.get_top_movers(limit=1)["rows"]] == ["UP"]
    assert tools.get_top_movers(date="2026-06-01")["rows"] == []  # no such partition

    # Model SQL is scoped by its arguments: only the named partitions are visible,
    # and the zero-padded month directories read as integers.
    seen = tools.query_datalake_sql(
        sql="SELECT symbol, month, count(*) FROM ohlcv_raw GROUP BY 1, 2 ORDER BY 1, 2",
        symbols=["cub"],
        start="2026-12-01",
        end="2026-12-31",
    )
    assert seen["rows"] == [["CUB", 12, 3]] and "hint" not in seen
    none = tools.query_datalake_sql(sql="SELECT 1 FROM ohlcv", symbols=["NOPE"])
    assert none["ok"] is False and none["error"] == "empty_scope"
    with pytest.raises(ValueError):
        tools.get_top_movers(date="yesterday")


def test_instrument_search_falls_back_to_stored_symbols(tmp_path, monkeypatch) -> None:
    """No master loaded (paper broker): a symbol check still answers from the lake."""
    from types import SimpleNamespace

    from tradex_agent import services, tools

    for name in ("RELIANCE", "RELINFRA", "TCS"):
        (tmp_path / f"symbol={name}").mkdir()
    monkeypatch.setattr(tools, "_lake", lambda: SimpleNamespace(_ohlcv_base_path=lambda: tmp_path))
    services.install(services.AgentServices(directory=SimpleNamespace(search=lambda *a, **k: [])))
    try:
        out = tools.instrument_search(query="Reliance Industries")
    finally:
        services.install(None)
    assert out["source"] == "datalake" and [r["symbol"] for r in out["results"]] == ["RELIANCE"]


def test_compute_indicator_returns_the_tail_with_ist_times(monkeypatch) -> None:
    from tradex_agent import tools

    sent: dict = {}

    def fake_api(method: str, path: str, *, body=None):
        sent.update(path=path, body=body)
        # 1796982000 is 2026-12-11 09:40 UTC, i.e. the 15:10 IST bar.
        points = [{"time": 1796982000 - 300 * (99 - i), "rsi": float(i)} for i in range(100)]
        return {"id": "rsi", "points": points, "meta": {"source": "datalake"}}

    monkeypatch.setattr(tools, "_api", fake_api)
    out = tools.compute_indicator(symbol="reliance", indicator="RSI", interval="1D", tail=3)
    assert sent["path"] == "/api/analytics/indicators/compute"
    assert sent["body"]["symbol"] == "RELIANCE" and sent["body"]["id"] == "rsi"
    assert "from" in sent["body"]  # daily bars get a window long enough to compute on
    assert out["count"] == 100 and [p["rsi"] for p in out["points"]] == [97.0, 98.0, 99.0]
    assert out["points"][-1]["time"] == "2026-12-11T15:10:00"


def test_a_failed_route_call_is_a_failed_tool(monkeypatch) -> None:
    from tradex_agent import tools

    refused = {"ok": False, "error": "http_422", "detail": "unknown indicator"}
    monkeypatch.setattr(tools, "_api", lambda *a, **k: refused)
    assert tools.compute_indicator(symbol="TCS", indicator="nope") == refused
    assert tools.run_scanner(scanner="x", as_of="2026-12-11T15:30:00") == refused


def test_services_are_context_isolated_across_threads() -> None:
    import threading

    q_a = object()
    q_b = object()
    barrier = threading.Barrier(2)
    seen: dict[str, object] = {}

    def worker(name: str, quotes_obj: object) -> None:
        services.install(services.AgentServices(quotes=quotes_obj))
        barrier.wait(timeout=5)
        seen[name] = services.current().quotes

    t_a = threading.Thread(target=worker, args=("a", q_a))
    t_b = threading.Thread(target=worker, args=("b", q_b))
    t_a.start()
    t_b.start()
    t_a.join(timeout=5)
    t_b.join(timeout=5)

    assert seen["a"] is q_a
    assert seen["b"] is q_b


def test_get_market_depth_calls_depth_service_with_index_fallback() -> None:
    import json

    from tradex_market_data.errors import InstrumentNotFound

    class _Depth:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int, str | None]] = []

        def depth(self, instrument_id: str, levels: int = 5, broker: str | None = None) -> dict:
            self.calls.append((instrument_id, levels, broker))
            if instrument_id == "NSE:NIFTY":
                raise InstrumentNotFound("unknown instrument")
            return {"instrument_id": instrument_id, "levels": levels, "bids": [], "asks": []}

    fake_depth = _Depth()
    services.install(services.AgentServices(depth=fake_depth))
    try:
        eq_body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "get_market_depth",
                    "arguments": {"symbol": "RELIANCE", "levels": 5},
                },
            }
        )
        idx_body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {
                    "name": "get_market_depth",
                    "arguments": {"symbol": "NIFTY", "levels": 5},
                },
            }
        )
    finally:
        services.install(None)

    assert eq_body["result"].get("isError") is None
    assert idx_body["result"].get("isError") is None
    assert fake_depth.calls == [
        ("NSE:RELIANCE", 5, None),
        ("NSE:NIFTY", 5, None),
        ("IDX:NIFTY", 5, None),
    ]
    assert json.loads(eq_body["result"]["content"][0]["text"])["instrument_id"] == "NSE:RELIANCE"
    assert json.loads(idx_body["result"]["content"][0]["text"])["instrument_id"] == "IDX:NIFTY"


def test_get_market_depth_rejects_out_of_range_levels_and_unknown_keys() -> None:
    from pydantic import ValidationError

    model = TOOL_ARG_MODELS["get_market_depth"]
    for bad in (
        {"symbol": "RELIANCE", "levels": 0},
        {"symbol": "RELIANCE", "levels": 31},
        {"symbol": "RELIANCE", "levels": True},
        {"symbol": "RELIANCE", "bogus": 1},
    ):
        with pytest.raises(ValidationError):
            model.model_validate(bad)


def test_get_broker_status_calls_system_status_route(monkeypatch) -> None:
    import json

    from tradex_agent import tools

    called: list[tuple[str, str]] = []

    def fake_api(method: str, path: str, *, body=None):
        called.append((method, path))
        return {"status": "ok", "ready": True, "brokers": []}

    monkeypatch.setattr(tools, "_api", fake_api)
    body = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {"name": "get_broker_status", "arguments": {}},
        }
    )
    assert body["result"].get("isError") is None
    assert called == [("GET", "/api/system/status")]
    payload = json.loads(body["result"]["content"][0]["text"])
    assert payload["status"] == "ok"


def _call_nse(arguments: dict) -> dict:
    return server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 104,
            "method": "tools/call",
            "params": {"name": "get_nse_market", "arguments": arguments},
        }
    )


@pytest.mark.parametrize(
    ("arguments", "path"),
    [
        ({}, "/api/market/nse/summary"),
        (
            {"view": "corporate-actions", "symbol": "M&M"},
            "/api/market/nse/corporate-actions?symbol=M%26M",
        ),
        (
            {"view": "valuation", "index": "Nifty Bank"},
            "/api/market/nse/valuation?index=Nifty+Bank",
        ),
    ],
)
def test_get_nse_market_asks_the_nse_route(monkeypatch, arguments, path) -> None:
    from tradex_agent import tools

    called: list[tuple[str, str]] = []

    def fake_api(method: str, path: str, *, body=None):
        called.append((method, path))
        return {"source": "NSE", "data": {}}

    monkeypatch.setattr(tools, "_api", fake_api)
    assert _call_nse(arguments)["result"].get("isError") is None
    assert called == [("GET", path)]


def test_get_nse_market_refuses_a_path_in_place_of_a_view(monkeypatch) -> None:
    from tradex_agent import tools

    called: list[str] = []
    monkeypatch.setattr(tools, "_api", lambda method, path, **k: called.append(path))
    result = _call_nse({"view": "../../orders"})["result"]
    assert result["isError"] and "view" in result["content"][0]["text"]
    assert called == []
