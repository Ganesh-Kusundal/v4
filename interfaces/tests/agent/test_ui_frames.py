"""The frame channel: what the pane is allowed to draw, and from what.

The point of these tests is the constraint, not the strings: a frame may name a
symbol, an interval or a run id, and may not carry a number a tool produced.
The last test drives a real turn through the loop, so the event the cockpit
receives is the one the loop actually emits.
"""

from __future__ import annotations

import pandas as pd
import pytest
from tradex_interfaces.agent.events import ToolCallFinished, UiFrame
from tradex_interfaces.agent.llm import ChatMessage, ToolCall
from tradex_interfaces.agent.loop import run_turn
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.agent.ui import frame_for, metrics_frame


def test_a_candles_frame_carries_the_reference_and_none_of_the_prices() -> None:
    frame = frame_for(
        "market_history",
        {},
        {"symbol": "RELIANCE", "interval": "1D", "bars": [{"close": 1402.55}]},
    )
    assert frame == 'root = Stack([Candles("RELIANCE", "1d")])'
    assert "1402" not in frame


def test_an_empty_window_draws_nothing_instead_of_a_flat_chart() -> None:
    assert frame_for("market_history", {}, {"symbol": "RELIANCE", "bars": []}) is None


def test_a_coverage_frame_needs_a_symbol() -> None:
    assert frame_for("data_coverage", {}, {"symbol": None, "last": None}) is None
    assert (
        frame_for("data_coverage", {}, {"symbol": "RELIANCE", "last": "2026-11-06T15:14:00"})
        == 'root = Stack([Coverage("RELIANCE")])'
    )


def test_an_unknown_interval_is_dropped_rather_than_written_into_the_frame() -> None:
    result = {"symbol": "RELIANCE", "interval": "7x", "bars": [{"close": 1}]}
    assert frame_for("market_history", {}, result) is None


def test_a_quote_in_a_symbol_cannot_escape_the_string() -> None:
    frame = frame_for("market_history", {}, {"symbol": 'A"B', "interval": "1D", "bars": [{}]})
    assert frame == 'root = Stack([Candles("A\\"B", "1d")])'


def test_the_metrics_frame_names_the_run_not_its_numbers() -> None:
    frame = metrics_frame("run_abc")
    assert frame == 'root = Stack([Metrics("run_abc")])'
    assert frame.count("run_abc") == 1


class _OneCallModel:
    """Asks for one tool, then answers with fixed text."""

    def __init__(self, call: ToolCall) -> None:
        self.call = call
        self.rounds = 0

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        self.rounds += 1
        if self.rounds == 1:
            return ChatMessage(role="assistant", content="", tool_calls=[self.call])
        return ChatMessage(role="assistant", content="done")


def test_a_turn_streams_the_frame_its_tool_earned(tmp_path, monkeypatch) -> None:
    class _EmptyStore:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def symbols(self) -> list[str]:
            return []

        def read(self, symbols=None, **kwargs) -> pd.DataFrame:
            return pd.DataFrame({"timestamp": pd.Series([], dtype="datetime64[ns]")})

    monkeypatch.setattr("tradex_market_data.parquet_storage.ParquetStorage", _EmptyStore)

    store = AgentStore(str(tmp_path / "agent.db"))
    session_id = store.create_session("frames")
    model = _OneCallModel(
        ToolCall(id="call_1", name="data_coverage", arguments={"symbol": "RELIANCE"})
    )

    events: list[object] = []
    run_turn(
        store=store,
        session_id=session_id,
        user_text="where does the lake end?",
        model=model,
        emit=events.append,
    )

    frames = [event.lang for event in events if isinstance(event, UiFrame)]
    assert frames == ['root = Stack([Coverage("RELIANCE")])']
    assert [e.status for e in events if isinstance(e, ToolCallFinished)] == ["ok"]

    wire = frames_event(events)
    assert "event: ui.frame" in wire
    assert '"lang":"root = Stack([Coverage(\\"RELIANCE\\")])"' in wire


def frames_event(events: list[object]) -> str:
    for event in events:
        if isinstance(event, UiFrame):
            return event.to_sse()
    raise AssertionError("no ui.frame event was emitted")


def test_a_failed_tool_emits_no_frame(tmp_path) -> None:
    store = AgentStore(str(tmp_path / "agent.db"))
    session_id = store.create_session("frames")
    model = _OneCallModel(
        ToolCall(
            id="call_1",
            name="backtest",
            arguments={
                "strategy": "magic_strategy",
                "symbol": "RELIANCE",
                "start": "2026-10-01",
                "end": "2026-10-31",
            },
        )
    )

    events: list[object] = []
    run_turn(
        store=store,
        session_id=session_id,
        user_text="backtest magic",
        model=model,
        emit=events.append,
    )

    assert [e for e in events if isinstance(e, UiFrame)] == []
    assert [e.status for e in events if isinstance(e, ToolCallFinished)] == ["error"]


def test_the_coverage_route_is_the_tool_the_agent_calls(monkeypatch) -> None:
    from tradex_interfaces.routes import agent as agent_routes

    monkeypatch.setattr(
        "tradex_market_data.parquet_storage.ParquetStorage",
        lambda *a, **k: type(
            "_S",
            (),
            {
                "symbols": lambda self: ["AAA", "BBB"],
                "read": lambda self, symbols=None, **kwargs: pd.DataFrame(
                    {"timestamp": pd.Series([], dtype="datetime64[ns]")}
                ),
            },
        )(),
    )

    assert agent_routes.get_coverage(symbol=None)["symbols"] == 2
    assert agent_routes.get_coverage(symbol="RELIANCE")["last"] is None


@pytest.mark.parametrize("name", ["market_history", "data_coverage"])
def test_the_route_rejects_a_bad_exchange_with_422(name: str, monkeypatch) -> None:
    from fastapi import HTTPException

    from tradex_interfaces.routes import agent as agent_routes

    with pytest.raises(HTTPException) as caught:
        agent_routes.get_coverage(symbol="RELIANCE", exchange="")
    assert caught.value.status_code == 422
