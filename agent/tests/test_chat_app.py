"""The Streamlit chat page: it loads, and a tool result becomes a chart and a table."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "chat_app.py"

BARS = [
    {"timestamp": f"2026-12-{d:02d}T00:00:00", "open": 100.0 + d, "high": 103.0 + d,
     "low": 99.0 + d, "close": 102.0 + d, "volume": 10.0}
    for d in (1, 2, 3, 4)
]
CALLS = [
    {"tool": "market_history", "args": {"symbol": "reliance"}, "result": {"count": 4, "bars": BARS}},
    {"tool": "compute_indicator", "args": {"symbol": "RELIANCE", "indicator": "sma"},
     "result": {"points": [{"time": b["timestamp"], "sma": b["close"]} for b in BARS]}},
    {"tool": "compute_indicator", "args": {"symbol": "RELIANCE", "indicator": "rsi"},
     "result": {"points": [{"time": b["timestamp"], "rsi": 55.0} for b in BARS]}},
    {"tool": "get_top_movers", "args": {}, "result": {"gainers": [{"symbol": "A", "pct": 3.1}]}},
]


def test_the_page_loads_with_no_backend():
    page = AppTest.from_file(str(APP)).run(timeout=30)
    assert not page.exception
    assert page.title[0].value == "TradeX chat"


def test_a_past_turn_draws_candles_with_its_indicators_and_tables():
    page = AppTest.from_file(str(APP))
    page.session_state["turns"] = [{"question": "q", "answer": "a", "calls": CALLS}]
    page.run(timeout=30)
    assert not page.exception
    charts = page.get("plotly_chart")
    assert len(charts) == 1
    spec = charts[0].proto.spec
    # sma sits in the price range (price pane); rsi does not (its own pane)
    assert '"name":"sma sma"' in spec and '"yaxis":"y2"' in spec
    assert len(page.dataframe) == 4


def test_an_answer_with_no_tool_call_is_flagged():
    page = AppTest.from_file(str(APP))
    page.session_state["turns"] = [{"question": "q", "answer": "CGCL closed at 248", "calls": []}]
    page.run(timeout=30)
    assert "No data was loaded" in page.warning[0].value


def test_an_indicator_with_no_bars_loaded_still_draws():
    page = AppTest.from_file(str(APP))
    page.session_state["turns"] = [{"question": "q", "answer": "a", "calls": CALLS[2:3]}]
    page.run(timeout=30)
    assert not page.exception
    assert len(page.get("plotly_chart")) == 1
