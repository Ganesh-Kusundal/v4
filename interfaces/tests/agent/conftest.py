"""Chat-model doubles for the loop tests: deterministic, no network.

The classes are exposed as *fixtures* (the class itself), not imported: this
repo has a root ``conftest.py`` on ``sys.path``, so ``from conftest import …``
resolves to that one, not to this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from tradex_interfaces.agent.llm import ChatMessage, TokenUsage, ToolCall


@dataclass
class ScriptedModel:
    """Asks for the scripted tool calls once, then answers with ``text``."""

    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    seen: list[list[ChatMessage]] = field(default_factory=list)
    tools_seen: list[list[dict]] = field(default_factory=list)
    calls: int = 0

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        self.calls += 1
        self.seen.append(list(messages))
        self.tools_seen.append(tools)
        if self.calls == 1 and self.tool_calls:
            return ChatMessage(
                role="assistant",
                content="",
                tool_calls=list(self.tool_calls),
                usage=self.usage,
            )
        return ChatMessage(role="assistant", content=self.text, usage=self.usage)


@dataclass
class AlwaysToolModel:
    """Never stops asking for a tool — what makes the step ceiling testable."""

    call: ToolCall
    usage: TokenUsage = field(default_factory=TokenUsage)
    calls: int = 0

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        self.calls += 1
        return ChatMessage(role="assistant", content="", tool_calls=[self.call], usage=self.usage)


@dataclass
class BrokenModel:
    """A provider that fails on the first call (missing key, network, SDK)."""

    error: Exception

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        raise self.error


@pytest.fixture
def scripted() -> type[ScriptedModel]:
    return ScriptedModel


@pytest.fixture
def always_tool() -> type[AlwaysToolModel]:
    return AlwaysToolModel


@pytest.fixture
def broken() -> type[BrokenModel]:
    return BrokenModel
