"""Anthropic (Claude) chat model adapter.

The ``anthropic`` SDK is an optional dependency (``tradex-interfaces[agent]``),
imported lazily so the agent core stays importable and testable without it.

Two shapes differ from OpenAI and are handled here, not in the loop:

* the system prompt is a top-level argument, so a ``role="system"`` message in
  the history is lifted out of the turn list;
* tool results are ``user`` messages containing a ``tool_result`` block, not a
  ``tool`` role.
"""

from __future__ import annotations

import os
from typing import Any

from tradex_interfaces.agent.llm import (
    AgentConfigError,
    ChatMessage,
    TokenUsage,
    ToolCall,
)

_DEFAULT_MODEL = "claude-3-5-sonnet-latest"
_DEFAULT_MAX_TOKENS = 4096


def _anthropic_tools(tools: list[dict]) -> list[dict[str, Any]]:
    """``TOOL_SPECS`` → Anthropic's ``name``/``input_schema`` tool shape."""
    out: list[dict[str, Any]] = []
    for spec in tools:
        schema = spec.get("inputSchema")
        out.append(
            {
                "name": spec["name"],
                "description": spec.get("description", ""),
                "input_schema": schema if isinstance(schema, dict) else {"type": "object"},
            }
        )
    return out


def _split_system(messages: list[ChatMessage]) -> tuple[str | None, list[ChatMessage]]:
    system_parts = [m.content for m in messages if m.role == "system" and m.content]
    turns = [m for m in messages if m.role != "system"]
    return ("\n\n".join(system_parts) or None), turns


def _anthropic_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            out.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": message.tool_call_id or "",
                            "content": message.content,
                        }
                    ],
                }
            )
        elif message.tool_calls:
            blocks: list[dict[str, Any]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            blocks.extend(
                {
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": call.arguments,
                }
                for call in message.tool_calls
            )
            out.append({"role": message.role, "content": blocks})
        else:
            out.append({"role": message.role, "content": message.content})
    return out


def _anthropic_complete(
    client: Any,
    *,
    model: str,
    messages: list[ChatMessage],
    tools: list[dict],
    max_tokens: int = _DEFAULT_MAX_TOKENS,
) -> ChatMessage:
    """One completion call. Module-level so a test can stand in for the SDK."""
    system, turns = _split_system(messages)
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": _anthropic_messages(turns),
    }
    if system:
        kwargs["system"] = system
    if tools:
        kwargs["tools"] = _anthropic_tools(tools)
    response = client.messages.create(**kwargs)

    text_parts: list[str] = []
    calls: list[ToolCall] = []
    for block in getattr(response, "content", None) or []:
        block_type = getattr(block, "type", "")
        if block_type == "text":
            text_parts.append(str(getattr(block, "text", "") or ""))
        elif block_type == "tool_use":
            raw_input = getattr(block, "input", None)
            calls.append(
                ToolCall(
                    name=str(getattr(block, "name", "") or ""),
                    arguments=dict(raw_input) if isinstance(raw_input, dict) else {},
                    id=str(getattr(block, "id", "") or ""),
                )
            )
    usage = getattr(response, "usage", None)
    return ChatMessage(
        role="assistant",
        content="".join(text_parts),
        tool_calls=calls,
        usage=TokenUsage(
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        ),
    )


def _build_client(api_key: str) -> Any:
    try:
        import anthropic  # optional dependency
    except ImportError as exc:
        raise AgentConfigError(
            "provider 'anthropic' is not configured: install the agent extra "
            "(pip install 'tradex-interfaces[agent]')"
        ) from exc
    return anthropic.Anthropic(api_key=api_key)


class AnthropicChatModel:
    def __init__(
        self,
        *,
        model: str | None = None,
        client: Any | None = None,
        api_key: str | None = None,
    ) -> None:
        self.provider = "anthropic"
        self._api_key = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY")
        self._model = model or os.getenv("TRADEX_AGENT_MODEL") or _DEFAULT_MODEL
        self._client = client

    def _require_client(self) -> Any:
        if not self._api_key:
            raise AgentConfigError("provider 'anthropic' is not configured: set ANTHROPIC_API_KEY")
        return self._client if self._client is not None else _build_client(self._api_key)

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        client = self._require_client()
        return _anthropic_complete(
            client, model=self._model, messages=list(messages), tools=list(tools)
        )
