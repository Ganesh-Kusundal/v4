"""OpenAI (and OpenRouter) chat model adapter.

The ``openai`` SDK is an optional dependency (``tradex-interfaces[agent]``),
imported lazily so the agent core stays importable and testable without it. The
previous version ignored the ``tools`` argument entirely, which made tool
calling impossible; it now maps :data:`TOOL_SPECS` to OpenAI's function schema
and parses ``tool_calls`` back out.

OpenRouter speaks the same wire format, so it is the same adapter with a
different base URL, key and default model — not a second implementation.
"""

from __future__ import annotations

import json
import os
from typing import Any

from tradex_interfaces.agent.llm import (
    AgentConfigError,
    ChatMessage,
    TokenUsage,
    ToolCall,
)

_API_KEY_ENV: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}
_DEFAULT_MODEL: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "openrouter": "openai/gpt-4o-mini",
}
_DEFAULT_BASE_URL: dict[str, str] = {
    "openrouter": os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
}


def _openai_tools(tools: list[dict]) -> list[dict[str, Any]]:
    """``TOOL_SPECS`` → OpenAI's ``[{"type": "function", "function": {...}}]``."""
    out: list[dict[str, Any]] = []
    for spec in tools:
        function: dict[str, Any] = {
            "name": spec["name"],
            "description": spec.get("description", ""),
        }
        schema = spec.get("inputSchema")
        if isinstance(schema, dict):
            function["parameters"] = schema
        out.append({"type": "function", "function": function})
    return out


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Model-supplied JSON. A malformed payload must not kill the turn."""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {"__raw_arguments": str(raw)}
    return parsed if isinstance(parsed, dict) else {"__raw_arguments": str(raw)}


def _openai_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id or "",
                    "content": message.content,
                }
            )
        elif message.tool_calls:
            out.append(
                {
                    "role": message.role,
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments),
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            )
        else:
            out.append({"role": message.role, "content": message.content})
    return out


def _openai_complete(
    client: Any,
    *,
    model: str,
    messages: list[ChatMessage],
    tools: list[dict],
) -> ChatMessage:
    """One completion call. Module-level so a test can stand in for the SDK."""
    kwargs: dict[str, Any] = {"model": model, "messages": _openai_messages(messages)}
    if tools:
        kwargs["tools"] = _openai_tools(tools)
    response = client.chat.completions.create(**kwargs)
    if not getattr(response, "choices", None):
        # OpenRouter answers 200 with {"error": ...} and no choices (rate limit,
        # model unavailable); indexing it surfaced as a NoneType TypeError.
        err = getattr(response, "error", None)
        detail = err.get("message") if isinstance(err, dict) else err
        raise RuntimeError(f"the model provider returned no answer: {detail or 'empty response'}")
    message = response.choices[0].message
    calls = [
        ToolCall(
            name=str(getattr(call.function, "name", "") or ""),
            arguments=_parse_arguments(getattr(call.function, "arguments", None)),
            id=str(getattr(call, "id", "") or ""),
        )
        for call in (getattr(message, "tool_calls", None) or [])
    ]
    usage = getattr(response, "usage", None)
    return ChatMessage(
        role="assistant",
        content=str(getattr(message, "content", "") or ""),
        tool_calls=calls,
        usage=TokenUsage(
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        ),
    )


_REQUEST_TIMEOUT_S = 120.0


def _build_client(provider: str, api_key: str) -> Any:
    try:
        import openai  # optional dependency
    except ImportError as exc:
        raise AgentConfigError(
            f"provider {provider!r} is not configured: install the agent extra "
            "(pip install 'tradex-interfaces[agent]')"
        ) from exc
    base_url = _DEFAULT_BASE_URL.get(provider)
    # The SDK default is 10 minutes per attempt; a hung provider held the turn that long.
    if base_url:
        return openai.OpenAI(api_key=api_key, base_url=base_url, timeout=_REQUEST_TIMEOUT_S)
    return openai.OpenAI(api_key=api_key, timeout=_REQUEST_TIMEOUT_S)


class OpenAIChatModel:
    """OpenAI or OpenRouter, selected by ``provider``."""

    def __init__(
        self,
        *,
        model: str | None = None,
        provider: str = "openai",
        client: Any | None = None,
        api_key: str | None = None,
    ) -> None:
        self.provider = provider
        key_env = _API_KEY_ENV.get(provider, "OPENAI_API_KEY")
        self._api_key = api_key if api_key is not None else os.getenv(key_env)
        self._model = (
            model or os.getenv("TRADEX_AGENT_MODEL") or _DEFAULT_MODEL.get(provider, "gpt-4o-mini")
        )
        self._client = client

    def _require_client(self) -> Any:
        if not self._api_key:
            key_env = _API_KEY_ENV.get(self.provider, "OPENAI_API_KEY")
            raise AgentConfigError(f"provider {self.provider!r} is not configured: set {key_env}")
        return (
            self._client
            if self._client is not None
            else _build_client(self.provider, self._api_key)
        )

    def complete(self, messages: list[ChatMessage], tools: list[dict]) -> ChatMessage:
        client = self._require_client()
        return _openai_complete(
            client, model=self._model, messages=list(messages), tools=list(tools)
        )
