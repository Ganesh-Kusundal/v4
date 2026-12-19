"""Tests for the FastMCP server exposing duck-analytics tools."""

from __future__ import annotations

import json

import pytest

from duck_analytics.mcp.server import (
    date_range,
    list_symbols,
    mcp,
    query,
    resample,
    run_breadth,
    schema,
    set_service,
)


@pytest.fixture()
def bound_mcp(service, catalog):
    set_service(service, catalog)
    try:
        yield
    finally:
        set_service(None, None)


def test_mcp_server_registers_all_nine_tools():
    registered = {t.name for t in mcp._tool_manager.list_tools()}
    assert registered == {
        "query",
        "schema",
        "list_symbols",
        "date_range",
        "resample",
        "run_screener",
        "run_breadth",
        "run_rs_score",
        "find_similar_patterns",
    }


def test_mcp_list_symbols_schema_and_date_range(bound_mcp):
    symbols_payload = json.loads(list_symbols())
    assert symbols_payload["symbols"] == ["RELIANCE", "TCS"]

    schema_payload = json.loads(schema("ohlcv"))
    assert schema_payload["view"] == "ohlcv"
    col_names = {col[0] for col in schema_payload["columns"]}
    assert {"symbol", "ts", "open", "high", "low", "close", "volume"}.issubset(col_names)

    dr_payload = json.loads(date_range("TCS"))
    assert dr_payload["symbol"] == "TCS"
    assert dr_payload["start"]
    assert dr_payload["end"]
    assert dr_payload["start"] < dr_payload["end"]


def test_mcp_query_executes_select_and_blocks_mutations(bound_mcp):
    ok_payload = json.loads(
        query("SELECT symbol, count(*) AS n FROM ohlcv WHERE symbol='TCS' GROUP BY symbol")
    )
    assert ok_payload["row_count"] == 1
    assert ok_payload["columns"] == ["symbol", "n"]
    assert ok_payload["rows"][0][0] == "TCS"
    assert ok_payload["rows"][0][1] > 0

    blocked_payload = json.loads(query("DROP VIEW ohlcv"))
    assert "error" in blocked_payload


def test_mcp_resample_and_breadth(bound_mcp):
    res_payload = json.loads(
        resample(
            "5m",
            "2026-08-05 00:00:00",
            "2026-08-06 23:59:59",
            symbols_json=json.dumps(["TCS"]),
        )
    )
    assert res_payload["columns"] == [
        "symbol",
        "bucket",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "n_bars",
    ]
    assert res_payload["row_count"] > 0

    breadth_payload = json.loads(
        run_breadth(as_of="2026-08-12 23:59:59", dma=2, timeframe="1d")
    )
    assert breadth_payload["point_in_time_safe"] is True
    assert "bucket" in breadth_payload["columns"]
    assert breadth_payload["row_count"] == 6


def test_breadth_and_pattern_load_are_not_cut_by_the_default_row_cap(lake):
    """Both failed on the real lake: breadth errored past 1000 days, and the
    pattern load was silently truncated to the alphabetically-first symbols."""
    from duck_analytics.catalog import DuckDBCatalog
    from duck_analytics.config import AnalyticsConfig
    from duck_analytics.patterns import load_daily_closes
    from duck_analytics.query import QueryService

    cfg = AnalyticsConfig(base_path=lake, default_row_limit=2, max_row_limit=6)
    catalog = DuckDBCatalog(cfg)
    try:
        svc = QueryService(catalog, cfg)
        set_service(svc, catalog)
        payload = json.loads(run_breadth(as_of="2026-08-12 23:59:59", dma=2, timeframe="1d"))
        assert payload["row_count"] == 6  # six days, default cap is 2

        df, dates = load_daily_closes(svc, end="2026-08-12", min_history=1)
        assert len(df) == 12 and len(dates) == 6  # 12 symbol-days, max cap is 6
        assert sorted(df["symbol"].unique()) == ["RELIANCE", "TCS"]
    finally:
        set_service(None, None)
        catalog.close()
