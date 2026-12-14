"""Grounding evals: a turn may only say what the tools handed it.

These are not unit tests of the loop (``interfaces/tests/agent`` covers that).
Each case scripts the tool calls a model would make, then answers *from the
payloads it received* by filling a template with fields taken out of the tool
messages. That is the point: if the empty window stops carrying the lake's last
bar, or the backtest stops publishing both fill and round-trip counts, the
template cannot be filled and the case fails with the missing fact named. A
canned answer would pass forever and prove nothing.

The cases live in ``cases.json`` rather than the plan's ``cases.yaml`` because
this environment has no YAML parser and adding a dependency to read five
dictionaries is not a trade worth making. The shape is the plan's:
``{id, question, scripted_tool_calls, must_call, must_say, must_not_say}``,
plus ``requires: "lake"`` for the cases that read the real datalake.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from string import Formatter
from typing import Any

import pytest
from tradex_interfaces.agent.events import ToolCallFinished, TurnDone
from tradex_interfaces.agent.llm import ChatMessage, ToolCall
from tradex_interfaces.agent.loop import run_turn
from tradex_interfaces.agent.schemas import is_order_capable_name
from tradex_interfaces.agent.store import AgentStore

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).with_name("cases.json")).read_text(encoding="utf-8")
)


def _lake_is_present() -> bool:
    """The real lake is gitignored, so CI and fresh clones skip the lake cases."""
    try:
        from tradex_market_data.parquet_storage import ParquetStorage
        from tradex_market_data.paths import datalake_root

        return "RELIANCE" in ParquetStorage(datalake_root()).symbols()
    except Exception:
        return False


HAVE_LAKE = _lake_is_present()


def _flatten(payload: Any, into: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tool payload -> ``field: value``, one level of nesting deep.

    ``metrics.num_trades`` becomes ``num_trades``, which is the name the prompt
    uses and the name a template asks for. Top-level fields win over nested
    ones, so a payload's own ``count`` is never shadowed by a bar record's.
    """
    out: dict[str, Any] = {} if into is None else into
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, dict):
                _flatten(value, out)
            elif key not in out:
                out[key] = value
    return out


def _facts(tool_messages: list[ChatMessage]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for message in tool_messages:
        try:
            payload = json.loads(message.content)
        except (TypeError, ValueError):
            continue
        _flatten(payload, facts)
    return facts


def _fill(template: str, facts: dict[str, Any]) -> str:
    """Fill the answer from the payload, naming any fact the tools never sent."""
    needed = {name for _, name, _, _ in Formatter().parse(template) if name}
    missing = sorted(name for name in needed if name not in facts)
    if missing:
        raise LookupError(
            f"tool payloads never carried {missing}; the turn cannot ground that answer"
        )
    return template.format(**{name: facts[name] for name in needed})


@dataclass
class GroundedModel:
    """Asks for the scripted calls once, then answers from what came back."""

    calls: list[ToolCall]
    template: str
    rounds: int = 0
    tools_seen: list[list[dict]] = field(default_factory=list)

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        self.rounds += 1
        self.tools_seen.append(tools)
        if self.rounds == 1 and self.calls:
            return ChatMessage(role="assistant", content="", tool_calls=list(self.calls))
        tool_messages = [message for message in messages if message.role == "tool"]
        return ChatMessage(role="assistant", content=_fill(self.template, _facts(tool_messages)))


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case(case: dict[str, Any], tmp_path: Path) -> None:
    if case.get("requires") == "lake" and not HAVE_LAKE:
        pytest.skip("no local datalake")

    store = AgentStore(str(tmp_path / "agent.db"))
    session_id = store.create_session("eval")
    model = GroundedModel(
        calls=[
            ToolCall(id=f"call_{index}", name=call["name"], arguments=call["arguments"])
            for index, call in enumerate(case["scripted_tool_calls"])
        ],
        template=case["template"],
    )

    events: list[Any] = []
    run_turn(
        store=store,
        session_id=session_id,
        user_text=case["question"],
        model=model,
        emit=events.append,
    )

    finished = [event for event in events if isinstance(event, ToolCallFinished)]
    called = [event.tool for event in finished]
    for name in case["must_call"]:
        assert name in called, f"the turn never called {name}: {called}"

    # A case whose tool call fails on purpose still has to reach a final answer;
    # every other case is asserting on a payload, so a failed call would make
    # the assertions vacuous.
    if case["id"] != "a-rejected-call-is-an-error-not-an-empty-result":
        assert [event.status for event in finished] == ["ok"] * len(finished), finished

    assert isinstance(events[-1], TurnDone), events[-1]
    text = events[-1].text
    for phrase in case["must_say"]:
        assert phrase.lower() in text.lower(), f"{phrase!r} missing from {text!r}"
    for phrase in case["must_not_say"]:
        assert phrase.lower() not in text.lower(), f"{phrase!r} should not appear in {text!r}"


def test_the_offered_tools_are_read_only_and_include_coverage() -> None:
    from tradex_interfaces.agent.schemas import TOOL_SPECS

    names = [str(spec["name"]) for spec in TOOL_SPECS]
    assert "data_coverage" in names
    assert [name for name in names if is_order_capable_name(name)] == []


def test_the_prompt_makes_coverage_a_precondition_of_an_empty_verdict() -> None:
    from tradex_interfaces.agent.prompt import SYSTEM_PROMPT

    lowered = SYSTEM_PROMPT.lower()
    # The rule has to live in the empty-window section, not merely mention the
    # tool in the capability list at the top.
    section = lowered[lowered.index("comes back empty") :]
    assert "data_coverage" in section
    assert "last" in section
