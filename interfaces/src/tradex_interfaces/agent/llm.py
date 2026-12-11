"""Pluggable chat models for the agent.

Provider-agnostic: :class:`ChatModel` is the seam. :class:`EchoChatModel` is
deterministic and needs no network, which is what makes the loop testable
offline — but it is now **opt-in by name**. It used to be the fallback whenever
a real provider was selected and something went wrong (no SDK, no key, a typo),
so a misconfigured deployment answered every question by repeating the user's
own prompt as if it were a result. A provider that cannot run raises
:class:`AgentConfigError` instead, and the server surfaces it.

Adapters are imported lazily and their SDKs are optional extras, so the core
package still imports without ``openai`` or ``anthropic`` installed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class AgentConfigError(RuntimeError):
    """The selected provider cannot run as configured (key or SDK missing)."""


@dataclass
class ToolCall:
    """One tool invocation requested by the model."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    #: The provider's own id for this call. Required to send a tool result
    #: back (both OpenAI and Anthropic match on it), so it is preserved.
    id: str = ""


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class ChatMessage:
    role: str
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    #: Set on ``role="tool"`` messages: which call this is the result of.
    tool_call_id: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)


@runtime_checkable
class ChatModel(Protocol):
    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage: ...


class EchoChatModel:
    """Deterministic stand-in: echoes the last user message. No network."""

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        last = next((m for m in reversed(messages) if m.role == "user"), None)
        return ChatMessage(role="assistant", content=last.content if last else "")


#: Providers this build can select by name.
PROVIDERS: tuple[str, ...] = ("echo", "openai", "anthropic", "openrouter")


def configured_provider() -> str:
    """``TRADEX_AGENT_PROVIDER``, normalized; empty means the default (echo)."""
    return os.getenv("TRADEX_AGENT_PROVIDER", "").strip().lower()


def get_chat_model(
    provider: str | None = None, *, model: str | None = None, api_key: str | None = None
) -> ChatModel:
    """Build the configured chat model.

    Raises :class:`AgentConfigError` for an unknown provider. A known provider
    whose key or SDK is missing is built here but **fails on first use** — the
    route constructs a model before it knows whether the turn will need it, and
    a missing key should be one clean error on the stream, not a 500 at
    construction. ``api_key`` (from the provider key store) wins over the
    environment variable; ``None`` falls back to it.

    Gemini is deliberately not a provider: nothing in this repo selects it.
    """
    name = (provider if provider is not None else configured_provider()).strip().lower()
    if name in ("", "echo"):
        return EchoChatModel()
    if name in ("anthropic", "claude"):
        from tradex_interfaces.agent.llm_anthropic import AnthropicChatModel

        return AnthropicChatModel(model=model, api_key=api_key)
    if name == "openai":
        from tradex_interfaces.agent.llm_openai import OpenAIChatModel

        return OpenAIChatModel(model=model, provider="openai", api_key=api_key)
    if name == "openrouter":
        from tradex_interfaces.agent.llm_openai import OpenAIChatModel

        return OpenAIChatModel(model=model, provider="openrouter", api_key=api_key)
    raise AgentConfigError(
        f"provider {name!r} is not configured (expected one of: {', '.join(PROVIDERS)})"
    )


__all__ = [
    "AgentConfigError",
    "ChatMessage",
    "ChatModel",
    "EchoChatModel",
    "PROVIDERS",
    "TokenUsage",
    "ToolCall",
    "configured_provider",
    "get_chat_model",
]
