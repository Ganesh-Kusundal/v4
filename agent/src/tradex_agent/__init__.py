"""MCP/agent surface over the deterministic core.

Tools are pure, JSON-safe functions (:mod:`tools`); the chat model is pluggable
(:mod:`llm`); the MCP stdio server (:mod:`server`) exposes the tools to any MCP
client. No LLM or broker is imported by default.

The names below are re-exported **lazily**. This module used to import
``server`` and ``tools`` eagerly, which meant that importing anything under
``tradex_agent`` — ``events`` included — dragged in analytics,
replay and the datalake loader: measured at ~6.6s of process-start cost on a
cold cache. The API server imports the agent router at construction, so every
deployment paid it even when no turn was ever run. ``from
tradex_agent import TOOL_SPECS`` still works; it just resolves on
first access instead of at package import.
"""

from __future__ import annotations

import importlib
from typing import Any

#: Public name → the module that defines it.
_EXPORTS: dict[str, str] = {
    "ChatMessage": "tradex_agent.llm",
    "ChatModel": "tradex_agent.llm",
    "EchoChatModel": "tradex_agent.llm",
    "TOOL_SPECS": "tradex_agent.tools",
    "backtest": "tradex_agent.tools",
    "bars_to_records": "tradex_agent.tools",
    "handle_request": "tradex_agent.server",
    "list_strategies": "tradex_agent.tools",
    "result_to_dict": "tradex_agent.tools",
    "run_backtest": "tradex_agent.tools",
    "serve": "tradex_agent.server",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value  # cache: one lookup per process
    return value


def __dir__() -> list[str]:
    return sorted(list(globals()) + __all__)
