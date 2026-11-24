"""Chat model selection: echo is opt-in, providers are real, tools are passed."""

from __future__ import annotations

import pytest
from tradex_interfaces.agent import llm_anthropic, llm_openai
from tradex_interfaces.agent.llm import (
    AgentConfigError,
    ChatMessage,
    ChatModel,
    EchoChatModel,
    TokenUsage,
    ToolCall,
    get_chat_model,
)
from tradex_interfaces.agent.schemas import TOOL_SPECS


def test_echo_returns_last_user_message() -> None:
    model = EchoChatModel()
    out = model.complete(
        [
            ChatMessage("user", "backtest RELIANCE"),
            ChatMessage("assistant", "ok"),
            ChatMessage("user", "now run it"),
        ],
        tools=[],
    )
    assert out.role == "assistant"
    assert out.content == "now run it"


def test_echo_with_no_user_message_is_empty() -> None:
    assert EchoChatModel().complete([], tools=[]).content == ""


def test_the_protocol_is_satisfied() -> None:
    assert isinstance(EchoChatModel(), ChatModel)


def test_default_model_is_echo_without_a_configured_provider(monkeypatch) -> None:
    monkeypatch.delenv("TRADEX_AGENT_PROVIDER", raising=False)
    assert isinstance(get_chat_model(), EchoChatModel)


def test_echo_must_be_asked_for_by_name(monkeypatch) -> None:
    monkeypatch.setenv("TRADEX_AGENT_PROVIDER", "echo")
    assert isinstance(get_chat_model(), EchoChatModel)


def test_a_configured_provider_without_a_key_raises_instead_of_echoing(monkeypatch) -> None:
    monkeypatch.setenv("TRADEX_AGENT_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    model = get_chat_model()
    with pytest.raises(AgentConfigError, match="not configured"):
        model.complete([ChatMessage("user", "hi")], TOOL_SPECS)


def test_an_unknown_provider_is_an_error_not_an_echo() -> None:
    with pytest.raises(AgentConfigError, match="not configured"):
        get_chat_model("opemai")


def test_openrouter_is_the_openai_adapter_with_another_base_url() -> None:
    model = get_chat_model("openrouter", model="openai/gpt-4o-mini")
    assert isinstance(model, llm_openai.OpenAIChatModel)
    assert model.provider == "openrouter"


def test_the_tools_argument_reaches_the_provider(monkeypatch) -> None:
    seen: dict = {}

    def fake_complete(client, *, model, messages, tools):
        seen.update(client=client, model=model, messages=messages, tools=tools)
        return ChatMessage(role="assistant", content="ok")

    monkeypatch.setattr(llm_openai, "_openai_complete", fake_complete)
    sentinel = object()
    model = llm_openai.OpenAIChatModel(model="gpt-4o-mini", client=sentinel, api_key="test-key")
    out = model.complete([ChatMessage("user", "hi")], TOOL_SPECS)
    assert out.content == "ok"
    assert seen["client"] is sentinel
    assert seen["tools"] == TOOL_SPECS
    assert seen["model"] == "gpt-4o-mini"


def test_anthropic_receives_tools_and_lifts_the_system_prompt(monkeypatch) -> None:
    seen: dict = {}

    def fake_complete(client, *, model, messages, tools):
        seen.update(model=model, messages=messages, tools=tools)
        return ChatMessage(role="assistant", content="ok")

    monkeypatch.setattr(llm_anthropic, "_anthropic_complete", fake_complete)
    model = llm_anthropic.AnthropicChatModel(client=object(), api_key="test-key")
    model.complete([ChatMessage("system", "be careful"), ChatMessage("user", "hi")], TOOL_SPECS)
    assert seen["tools"] == TOOL_SPECS
    assert [m.role for m in seen["messages"]] == ["system", "user"]


def test_openai_maps_tool_specs_and_parses_tool_calls() -> None:
    captured: dict = {}

    class _Function:
        name = "list_strategies"
        arguments = "{}"

    class _Call:
        id = "call_1"
        function = _Function()

    class _Message:
        content = None
        tool_calls = [_Call()]

    class _Choice:
        message = _Message()

    class _Response:
        choices = [_Choice()]
        usage = type("U", (), {"prompt_tokens": 11, "completion_tokens": 3})()

    class _Completions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response()

    client = type("C", (), {"chat": type("Chat", (), {"completions": _Completions()})()})()

    out = llm_openai._openai_complete(
        client, model="gpt-4o-mini", messages=[ChatMessage("user", "list")], tools=TOOL_SPECS
    )

    assert captured["tools"][0]["type"] == "function"
    assert captured["tools"][0]["function"]["name"] == "backtest"
    assert out.tool_calls == [ToolCall(name="list_strategies", arguments={}, id="call_1")]
    assert out.usage == TokenUsage(input_tokens=11, output_tokens=3)


def test_anthropic_parses_text_and_tool_use_blocks() -> None:
    class _Text:
        type = "text"
        text = "running it"

    class _ToolUse:
        type = "tool_use"
        id = "toolu_1"
        name = "market_history"
        input = {"symbol": "RELIANCE"}

    class _Response:
        content = [_Text(), _ToolUse()]
        usage = type("U", (), {"input_tokens": 7, "output_tokens": 2})()

    class _Messages:
        def create(self, **kwargs):
            return _Response()

    client = type("C", (), {"messages": _Messages()})()

    out = llm_anthropic._anthropic_complete(
        client, model="claude", messages=[ChatMessage("user", "hi")], tools=TOOL_SPECS
    )

    assert out.content == "running it"
    assert out.tool_calls == [
        ToolCall(name="market_history", arguments={"symbol": "RELIANCE"}, id="toolu_1")
    ]
    assert out.usage == TokenUsage(input_tokens=7, output_tokens=2)


def test_a_tool_result_is_sent_back_as_the_matching_call() -> None:
    messages = [
        ChatMessage("user", "run it"),
        ChatMessage(
            "assistant",
            tool_calls=[ToolCall(name="list_strategies", arguments={}, id="call_1")],
        ),
        ChatMessage("tool", "['sma_cross']", tool_call_id="call_1"),
    ]
    openai_payload = llm_openai._openai_messages(messages)
    assert openai_payload[-1] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "['sma_cross']",
    }
    anthropic_payload = llm_anthropic._anthropic_messages(messages)
    assert anthropic_payload[-1]["content"][0]["tool_use_id"] == "call_1"


def test_malformed_tool_arguments_do_not_kill_the_turn() -> None:
    assert llm_openai._parse_arguments("{not json") == {"__raw_arguments": "{not json"}
    assert llm_openai._parse_arguments('{"symbol": "TCS"}') == {"symbol": "TCS"}
